"""Independent, closed validation of G10 raw lifecycle evidence."""

from __future__ import annotations

import csv
from collections import Counter
import hashlib
from pathlib import Path
import re
from typing import Any, Iterable, Iterator

from varp.g10_g07_evidence import validate_g07_evidence
from varp.g10_profiles import EXPECTED_RATES, load_and_validate
from varp.g10_route_proof import derive_route_proof
from varp.workbench_support import canonical_json, strict_json_bytes


REGISTRY = Path("schemas/g10/raw_evidence_registry.json")
REGISTRY_SHA256 = (
    "65575d74bbf736efa0e81f31e95c25a320b7e8484992ba773ebde980f7363c06"
)
UINT64_MAX = (1 << 64) - 1
BACKEND_KEYS = {
    "status",
    "execution_case_id",
    "original_case_id",
    "resolved_execution_config_sha256",
    "backend_elaboration_key_sha256",
    "backend_runtime_key_sha256",
    "repetition",
    "topology",
    "channels",
    "profile_rate_mtps",
    "config_sha256",
    "normalized_profile_sha256",
    "main_period_fs",
    "main_phase_fs",
    "link_period_fs",
    "link_phase_fs",
    "memory_period_fs",
    "memory_phase_fs",
    "dram_period_fs",
    "dram_phase_fs",
    "workload",
    "seed",
    "max_in_flight",
    "native_bridge_capacity",
    "memory_queue_depth",
    "consumer_numerator",
    "consumer_denominator",
    "consumer_fifo_depth",
    "reorder_depth",
    "mapping_policy_id",
    "prefetch_policy_id",
    "prefetch_distance_tiles",
    "double_buffer_depth",
    "link_header_bytes",
    "link_crc_bytes",
    "link_error_rate_ppm",
    "link_error_seed",
    "warmup_requests",
    "measured_requests",
    "measured_payload_bytes",
    "scheduler_warmup_transactions",
    "scheduler_measured_transactions",
    "measured_bank_conflicts",
    "scheduler_trace_validated",
    "dram_final_stats_validated",
    "warmup_boundary_dram_cycle",
    "final_dram_cycle",
    "measurement_start_fs",
    "measurement_end_fs",
    "measurement_main_cycles",
    "measurement_link_cycles",
    "measurement_memory_fpga_cycles",
    "rtl_requests_accepted",
    "rtl_requests_issued",
    "rtl_internal_bursts_issued",
    "rtl_requests_completed",
    "rtl_delivered_payload_bytes",
    "rtl_consumed_payload_bytes",
    "consumer_active_main_cycles",
    "rtl_npu_starvation_main_cycles",
    "rtl_link_wait_main_cycles",
    "rtl_main_reorder_wait_main_cycles",
    "rtl_memory_ingress_reorder_wait_cycles",
    "rtl_wire_bytes",
    "rtl_link_busy_beats",
    "rtl_link_credit_stall_cycles",
    "rtl_link_rx_fifo_stall_cycles",
    "rtl_memory_command_wait_cycles",
    "rtl_memory_queue_occupancy_area",
    "dram_channel_busy_cycles",
    "dram_channel_row_hits",
    "dram_channel_row_misses",
    "main_cycles",
    "link_cycles",
    "memory_cycles",
}
LEDGER_SCHEMA_KEYS = {
    "columns",
    "text_columns",
    "signed_columns",
    "allowed_text",
    "epoch",
    "production_role",
}
DOMAINS = ("main", "link", "memory", "dram")
MAPPING_POLICIES = (
    "linear",
    "burst_interleaved",
    "output_partition",
    "lane_affine",
    "bank_aware",
)
G10_RANKS = 2
G10_BANKS = 8
G10_ROWS = 65_536
G10_BURST_COLUMNS = 64
G10_NATIVE_COLUMNS = 128


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_registry(project_root: Path) -> dict[str, Any]:
    path = project_root / REGISTRY
    if _sha256(path) != REGISTRY_SHA256:
        raise ValueError("G10 raw-evidence registry digest mismatch")
    registry = strict_json_bytes(path.read_bytes())
    if set(registry) != {
        "schema_version",
        "integer_lexeme",
        "signed_integer_lexeme",
        "traffic_classes",
        "ledgers",
    }:
        raise ValueError("G10 raw-evidence registry keys are not closed")
    if registry["schema_version"] != "varp.g10.raw-evidence-registry.v1":
        raise ValueError("unexpected G10 raw-evidence registry schema")
    if registry["traffic_classes"] != {"0": "demand", "1": "prefetch"}:
        raise ValueError("unexpected G10 raw-evidence traffic classes")
    expected_files = {
        "warmup_events.csv",
        "demand_ledger.csv",
        "burst_events.csv",
        "mapping_events.csv",
        "dram_events.csv",
        "response_events.csv",
        "consumer_events.csv",
        "clock_events.csv",
        "occupancy_events.csv",
        "queue_warmup_events.csv",
        "queue_events.csv",
        "prefetch_warmup_events.csv",
        "prefetch_events.csv",
        "link_warmup_events.csv",
        "link_events.csv",
    }
    if set(registry["ledgers"]) != expected_files:
        raise ValueError("G10 raw-evidence ledger inventory is not closed")
    for name, schema in registry["ledgers"].items():
        if set(schema) != LEDGER_SCHEMA_KEYS:
            raise ValueError(f"G10 raw-evidence schema keys differ: {name}")
        columns = schema["columns"]
        if (
            not isinstance(columns, list)
            or not columns
            or len(columns) != len(set(columns))
            or not set(schema["text_columns"]).issubset(columns)
            or not set(schema["signed_columns"]).issubset(columns)
            or set(schema["allowed_text"]) != set(schema["text_columns"])
            or schema["epoch"] not in (0, 1)
            or schema["production_role"] not in ("required", "staging_only")
        ):
            raise ValueError(f"invalid G10 raw-evidence schema: {name}")
    if (
        registry["ledgers"]["occupancy_events.csv"]["production_role"]
        != "staging_only"
        or any(
            schema["production_role"] != "required"
            for name, schema in registry["ledgers"].items()
            if name != "occupancy_events.csv"
        )
    ):
        raise ValueError("G10 raw-evidence production roles differ")
    return registry


def _load_backend(root: Path) -> dict[str, Any]:
    backend = strict_json_bytes((root / "backend.json").read_bytes())
    if set(backend) != BACKEND_KEYS:
        raise ValueError("G10 backend summary keys are not closed")
    integer_keys = BACKEND_KEYS - {
        "status",
        "topology",
        "execution_case_id",
        "original_case_id",
        "resolved_execution_config_sha256",
        "backend_elaboration_key_sha256",
        "backend_runtime_key_sha256",
        "config_sha256",
        "normalized_profile_sha256",
        "workload",
        "scheduler_trace_validated",
        "dram_final_stats_validated",
        "dram_channel_busy_cycles",
        "dram_channel_row_hits",
        "dram_channel_row_misses",
    }
    if any(
        isinstance(backend[key], bool)
        or not isinstance(backend[key], int)
        or backend[key] < 0
        or backend[key] > UINT64_MAX
        for key in integer_keys
    ):
        raise ValueError("G10 backend integer field mismatch")
    digest = re.compile(r"^[0-9a-f]{64}$")
    channel_vectors = (
        backend["dram_channel_busy_cycles"],
        backend["dram_channel_row_hits"],
        backend["dram_channel_row_misses"],
    )
    if (
        backend["status"] != "succeeded_component"
        or any(
            not digest.fullmatch(backend[name])
            for name in (
                "execution_case_id",
                "original_case_id",
                "resolved_execution_config_sha256",
                "backend_elaboration_key_sha256",
                "backend_runtime_key_sha256",
            )
        )
        or backend["repetition"] not in range(5)
        or backend["topology"] not in ("direct", "linked")
        or backend["channels"] <= 0
        or any(
            not isinstance(vector, list)
            or len(vector) != backend["channels"]
            or any(
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
                or value > UINT64_MAX
                for value in vector
            )
            for vector in channel_vectors
        )
        or backend["profile_rate_mtps"] not in (800, 1066, 1333, 1600)
        or backend["workload"] not in ("attention", "lm_head", "mlp")
        or backend["seed"] not in (7, 19, 43)
        or not 0 < backend["max_in_flight"] <= 1_000_000
        or backend["native_bridge_capacity"] != 2
        or backend["memory_queue_depth"] not in (4, 8, 16, 32)
        or (
            backend["consumer_numerator"],
            backend["consumer_denominator"],
        )
        not in ((3, 2), (16, 1), (48, 1))
        or backend["consumer_fifo_depth"] != 16
        or backend["reorder_depth"] != 16
        or backend["mapping_policy_id"] not in range(5)
        or (
            backend["prefetch_policy_id"],
            backend["prefetch_distance_tiles"],
            backend["double_buffer_depth"],
        )
        not in {
            (0, 0, 0),
            (1, 1, 2),
            (2, 2, 2),
            (2, 4, 2),
            (2, 8, 2),
            (3, 1, 2),
        }
        or (
            backend["topology"] == "direct"
            and (
                backend["link_header_bytes"],
                backend["link_crc_bytes"],
                backend["link_error_rate_ppm"],
                backend["link_error_seed"],
            )
            != (0, 0, 0, 0)
        )
        or (
            backend["topology"] == "linked"
            and (
                backend["link_header_bytes"],
                backend["link_crc_bytes"],
                backend["link_error_rate_ppm"],
                backend["link_error_seed"],
            )
            != (8, 0, 0, 1)
        )
        or not digest.fullmatch(backend["config_sha256"])
        or not digest.fullmatch(backend["normalized_profile_sha256"])
        or backend["warmup_requests"] != 1
        or backend["measured_requests"] <= 0
        or backend["measured_payload_bytes"] <= 0
        or backend["scheduler_warmup_transactions"] <= 0
        or backend["scheduler_measured_transactions"] <= 0
        or backend["measurement_end_fs"]
        <= backend["measurement_start_fs"]
        or backend["measurement_main_cycles"] <= 0
        or backend["measurement_memory_fpga_cycles"] <= 0
        or backend["rtl_requests_accepted"]
        != backend["measured_requests"]
        or backend["rtl_requests_completed"]
        != backend["measured_requests"]
        or backend["rtl_delivered_payload_bytes"]
        != backend["measured_payload_bytes"]
        or backend["rtl_consumed_payload_bytes"]
        != backend["measured_payload_bytes"]
        or backend["consumer_active_main_cycles"] <= 0
        or backend["rtl_npu_starvation_main_cycles"]
        > backend["consumer_active_main_cycles"]
        or any(
            value
            > backend["final_dram_cycle"]
            - backend["warmup_boundary_dram_cycle"]
            for value in backend["dram_channel_busy_cycles"]
        )
        or (
            backend["topology"] == "direct"
            and any(
                backend[name] != 0
                for name in (
                    "measurement_link_cycles",
                    "rtl_link_wait_main_cycles",
                    "rtl_main_reorder_wait_main_cycles",
                    "rtl_memory_ingress_reorder_wait_cycles",
                    "rtl_wire_bytes",
                    "rtl_link_busy_beats",
                    "rtl_link_credit_stall_cycles",
                    "rtl_link_rx_fifo_stall_cycles",
                )
            )
        )
        or (
            backend["topology"] == "linked"
            and (
                backend["measurement_link_cycles"] <= 0
                or backend["rtl_wire_bytes"] <= 0
            )
        )
        or backend["main_period_fs"] <= 0
        or backend["link_period_fs"] <= 0
        or backend["memory_period_fs"] <= 0
        or backend["dram_period_fs"] <= 0
        or backend["main_phase_fs"] >= backend["main_period_fs"]
        or backend["link_phase_fs"] >= backend["link_period_fs"]
        or backend["memory_phase_fs"] >= backend["memory_period_fs"]
        or backend["dram_phase_fs"] >= backend["dram_period_fs"]
        or backend["scheduler_trace_validated"] is not True
        or backend["dram_final_stats_validated"] is not True
    ):
        raise ValueError("invalid G10 backend summary")
    if (
        sum(backend["dram_channel_row_hits"])
        + sum(backend["dram_channel_row_misses"])
        != backend["scheduler_measured_transactions"]
    ):
        raise ValueError("G10 scheduler summary differs from DRAM metrics")
    return backend


def _rows(
    root: Path,
    name: str,
    schema: dict[str, Any],
    unsigned: re.Pattern[str],
    signed: re.Pattern[str],
) -> Iterator[dict[str, int | str]]:
    primary = root / name
    archived = root / "simulator" / "files" / "raw" / name
    if primary.exists() and archived.exists():
        raise ValueError(f"duplicate G10 raw-evidence ledger: {name}")
    path = primary if primary.exists() else archived
    if not path.is_file():
        raise ValueError(f"missing G10 raw-evidence ledger: {name}")
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        try:
            header = next(reader)
        except StopIteration as error:
            raise ValueError(f"empty G10 raw-evidence ledger: {name}") from error
        if header != schema["columns"]:
            raise ValueError(f"G10 raw-evidence header mismatch: {name}")
        text_columns = set(schema["text_columns"])
        signed_columns = set(schema["signed_columns"])
        allowed_text = schema["allowed_text"]
        for line_number, values in enumerate(reader, 2):
            if len(values) != len(header):
                raise ValueError(
                    f"G10 raw-evidence row width mismatch: {name}:{line_number}"
                )
            row: dict[str, int | str] = {}
            for column, value in zip(header, values, strict=True):
                if column in text_columns:
                    if value not in allowed_text[column]:
                        raise ValueError(
                            "G10 raw-evidence text value mismatch: "
                            f"{name}:{line_number}:{column}"
                        )
                    row[column] = value
                    continue
                pattern = signed if column in signed_columns else unsigned
                if not pattern.fullmatch(value):
                    raise ValueError(
                        "G10 raw-evidence integer lexeme mismatch: "
                        f"{name}:{line_number}:{column}"
                    )
                parsed = int(value)
                if parsed > UINT64_MAX or parsed < -(1 << 63):
                    raise ValueError(
                        f"G10 raw-evidence integer range mismatch: {name}"
                    )
                row[column] = parsed
            if row.get("epoch") != schema["epoch"]:
                raise ValueError(
                    f"G10 raw-evidence epoch partition mismatch: {name}"
                )
            yield row


def _unique(
    rows: Iterable[dict[str, int | str]],
    columns: tuple[str, ...],
    label: str,
) -> dict[tuple[int | str, ...], dict[str, int | str]]:
    result: dict[tuple[int | str, ...], dict[str, int | str]] = {}
    for row in rows:
        key = tuple(row[column] for column in columns)
        if key in result:
            raise ValueError(f"duplicate G10 raw-evidence {label}")
        result[key] = row
    return result


def _clock_key(row: dict[str, int | str], cycle: str) -> tuple[int, int]:
    return int(row["time_fs"]), int(row[cycle])


def _validate_warmup(
    rows: list[dict[str, int | str]],
    backend: dict[str, Any],
    first_active: dict[str, int],
    periods: dict[str, int],
) -> tuple[
    dict[str, tuple[int, int]],
    dict[str, set[tuple[int, int]]],
    dict[str, int],
]:
    event_rows: dict[str, list[dict[str, int | str]]] = {}
    clock_state: dict[str, tuple[int, int]] = {}
    clock_keys = {domain: set() for domain in DOMAINS}
    clock_phases = {domain: {} for domain in DOMAINS}
    lifecycle_keys = {domain: set() for domain in DOMAINS}
    for row in rows:
        event = str(row["event"])
        event_rows.setdefault(event, []).append(row)
        if event.startswith("clock_"):
            domain = event.removeprefix("clock_")
            index = int(row["domain_cycle"])
            time_fs = int(row["time_fs"])
            previous = clock_state.get(domain)
            if (
                (
                    previous is None
                    and (index != 0 or time_fs != first_active[domain])
                )
                or (
                    previous is not None
                    and (
                        index != previous[0] + 1
                        or time_fs - previous[1] != periods[domain]
                    )
                )
                or int(row["run_phase"]) not in (1, 2, 3)
            ):
                raise ValueError("G10 warmup clock sequence mismatch")
            clock_state[domain] = (index, time_fs)
            clock_keys[domain].add((time_fs, index))
            clock_phases[domain][(time_fs, index)] = int(row["run_phase"])
    if set(clock_state) != set(DOMAINS):
        raise ValueError("G10 warmup clock domain coverage mismatch")
    exact_counts = {
        "request_accept": 1,
        "burst_command": 1,
        "terminal": 1,
    }
    for event, count in exact_counts.items():
        if len(event_rows.get(event, [])) != count:
            raise ValueError(f"G10 warmup {event} count mismatch")
    for event in ("dram_issue", "dram_schedule", "dram_callback"):
        if not event_rows.get(event):
            raise ValueError(f"G10 warmup {event} is absent")
    def native_identity(
        row: dict[str, int | str],
    ) -> tuple[int | str, ...]:
        return (
            row["request_id"],
            row["internal_burst_index"],
            row["native_index"],
            row["address_bytes"],
            row["length_bytes"],
            row["channel"],
        )

    native_counters = [
        Counter(native_identity(row) for row in event_rows[event])
        for event in ("dram_issue", "dram_schedule", "dram_callback")
    ]
    native_order: dict[tuple[int | str, ...], list[str]] = {}
    for row in rows:
        event = str(row["event"])
        if event in ("dram_issue", "dram_schedule", "dram_callback"):
            native_order.setdefault(native_identity(row), []).append(event)
    if (
        native_counters[0] != native_counters[1]
        or native_counters[0] != native_counters[2]
        or any(
            count != 1
            for counter in native_counters
            for count in counter.values()
        )
        or any(
            order != ["dram_issue", "dram_schedule", "dram_callback"]
            for order in native_order.values()
        )
    ):
        raise ValueError("G10 warmup native lifecycle mismatch")
    request = event_rows["request_accept"][0]
    terminal = event_rows["terminal"][0]
    if (
        terminal["request_id"] != request["request_id"]
        or terminal["sequence_id"] != request["sequence_id"]
        or terminal["transport_ordinal"] != request["transport_ordinal"]
        or terminal["address_bytes"] != request["address_bytes"]
        or terminal["length_bytes"] != request["length_bytes"]
        or terminal["data_tag"] != request["data_tag"]
        or int(terminal["channel"]) >= backend["channels"]
    ):
        raise ValueError("G10 warmup request/terminal semantics mismatch")
    domain_for = {
        "request_accept": "main",
        "terminal": "main",
        "burst_command": (
            "main" if backend["topology"] == "direct" else "memory"
        ),
        "dram_issue": "dram",
        "dram_schedule": "dram",
        "dram_callback": "dram",
    }
    for event, domain in domain_for.items():
        for row in event_rows[event]:
            key = _clock_key(row, "domain_cycle")
            lifecycle_keys[domain].add(key)
            if event == "request_accept":
                expected_event_phase, expected_clock_phase = 1, 2
            elif event == "terminal":
                expected_event_phase, expected_clock_phase = 2, 3
            else:
                expected_event_phase = expected_clock_phase = 2
            if (
                row["run_phase"] != expected_event_phase
                or clock_phases[domain].get(key) != expected_clock_phase
            ):
                raise ValueError("G10 warmup lifecycle phase mismatch")
    if any(
        not lifecycle_keys[domain].issubset(clock_keys[domain])
        for domain in DOMAINS
    ):
        raise ValueError("G10 warmup lifecycle lacks its canonical clock edge")
    return clock_state, {domain: set() for domain in DOMAINS}, {
        event: len(event_rows.get(event, []))
        for event in (
            "request_accept",
            "burst_command",
            "dram_issue",
            "dram_schedule",
            "dram_callback",
            "terminal",
        )
    }


def _validate_request_lifecycle(
    demand_rows: list[dict[str, int | str]],
    response_rows: list[dict[str, int | str]],
    consumer_rows: list[dict[str, int | str]],
    backend: dict[str, Any],
) -> tuple[
    dict[int, dict[str, int | str]],
    dict[int, dict[str, int | str]],
    dict[str, set[tuple[int, int]]],
]:
    demand_index = {
        int(key[0]): row
        for key, row in _unique(
            demand_rows, ("request_id",), "demand request"
        ).items()
    }
    response_index = {
        int(key[0]): row
        for key, row in _unique(
            response_rows, ("request_id",), "response request"
        ).items()
    }
    consumer_index = {
        int(key[0]): row
        for key, row in _unique(
            consumer_rows, ("request_id",), "consumer request"
        ).items()
    }
    expected = set(range(backend["measured_requests"]))
    if (
        set(demand_index) != expected
        or set(response_index) != expected
        or set(consumer_index) != expected
        or {int(row["transport_ordinal"]) for row in demand_rows} != expected
        or sum(int(row["length_bytes"]) for row in demand_rows)
        != backend["measured_payload_bytes"]
    ):
        raise ValueError("G10 measured request conservation mismatch")
    clock_keys = {domain: set() for domain in DOMAINS}
    for request_id in expected:
        demand = demand_index[request_id]
        response = response_index[request_id]
        consumer = consumer_index[request_id]
        if (
            demand["traffic_class"] != 0
            or demand["operation"] not in (0, 1)
            or int(demand["length_bytes"]) <= 0
            or int(demand["burst_count"]) <= 0
            or int(demand["burst_index"]) >= int(demand["burst_count"])
            or response["transport_ordinal"] != demand["transport_ordinal"]
            or response["sequence_id"] != demand["sequence_id"]
            or response["address_bytes"] != demand["address_bytes"]
            or response["length_bytes"] != demand["length_bytes"]
            or response["data_tag"] != demand["expected_data_tag"]
            or response["status"] != 0
            or response["flags"] != demand["flags"]
            or response["error_code"] != 0
            or int(response["channel_id"]) >= backend["channels"]
            or consumer["transport_ordinal"] != demand["transport_ordinal"]
            or consumer["payload_bytes"] != demand["length_bytes"]
            or consumer["data_tag"] != demand["expected_data_tag"]
            or _clock_key(response, "main_cycle")
            != _clock_key(consumer, "main_cycle")
        ):
            raise ValueError("G10 measured request semantics mismatch")
        clock_keys["main"].add(_clock_key(demand, "main_cycle"))
        clock_keys["main"].add(_clock_key(response, "main_cycle"))
    return demand_index, response_index, clock_keys


def _validate_bursts(
    rows: list[dict[str, int | str]],
    demands: dict[int, dict[str, int | str]],
    backend: dict[str, Any],
) -> tuple[
    dict[tuple[int, int, int], dict[str, int | str]],
    dict[str, set[tuple[int, int]]],
]:
    bursts = {
        (int(key[0]), int(key[1]), int(key[2])): row
        for key, row in _unique(
            rows,
            ("traffic_class", "request_id", "internal_burst_index"),
            "burst identity",
        ).items()
    }
    demand_bursts: dict[int, list[dict[str, int | str]]] = {}
    domain = "main" if backend["topology"] == "direct" else "memory"
    clock_keys = {item: set() for item in DOMAINS}
    for (traffic_class, request_id, burst_index), row in bursts.items():
        if (
            traffic_class not in (0, 1)
            or row["operation"] not in (0, 1)
            or int(row["channel"]) >= backend["channels"]
            or int(row["rank"]) >= G10_RANKS
            or int(row["bank"]) >= G10_BANKS
            or int(row["row"]) >= G10_ROWS
            or int(row["column"]) >= G10_BURST_COLUMNS
            or int(row["length_bytes"]) <= 0
            or int(row["length_bytes"]) > 128
        ):
            raise ValueError("invalid G10 burst evidence")
        if traffic_class == 0:
            demand = demands.get(request_id)
            if demand is None:
                raise ValueError("orphan G10 demand burst")
            expected_count = (int(demand["length_bytes"]) + 127) // 128
            if (
                row["sequence_id"] != demand["sequence_id"]
                or row["operation"] != demand["operation"]
                or row["internal_burst_count"] != expected_count
                or row["address_bytes"]
                != int(demand["address_bytes"]) + 128 * burst_index
                or row["length_bytes"]
                != min(
                    128,
                    int(demand["length_bytes"]) - 128 * burst_index,
                )
            ):
                raise ValueError("G10 demand burst semantics mismatch")
            demand_bursts.setdefault(request_id, []).append(row)
        elif request_id < (1 << 31) or request_id in demands:
            raise ValueError("invalid G10 prefetch burst identity")
        clock_keys[domain].add(_clock_key(row, "domain_cycle"))
    if (
        backend["topology"] == "direct"
        and set(demand_bursts) != set(demands)
    ):
        raise ValueError("G10 direct demand burst coverage mismatch")
    for request_id, group in demand_bursts.items():
        count = int(group[0]["internal_burst_count"])
        if {int(row["internal_burst_index"]) for row in group} != set(
            range(count)
        ):
            raise ValueError(
                f"G10 demand burst index coverage mismatch: {request_id}"
            )
    return bursts, clock_keys


def _mapping_coordinate(
    policy: str,
    demand: dict[str, int | str],
    burst: dict[str, int | str],
    channels: int,
) -> tuple[int, int, int, int, int]:
    burst_number = int(burst["address_bytes"]) // 128
    if policy == "linear":
        channel_span = G10_BURST_COLUMNS * G10_BANKS
        channel = (burst_number // channel_span) % channels
        lower = burst_number % channel_span
        upper = burst_number // (channel_span * channels)
        coordinate_index = upper * channel_span + lower
    elif policy == "burst_interleaved":
        channel = burst_number % channels
        coordinate_index = burst_number // channels
    elif policy == "output_partition":
        channel = int(demand["tile_id"]) % channels
        coordinate_index = burst_number
    elif policy == "lane_affine":
        channel = (
            int(demand["stream_id"])
            + int(demand["tile_id"])
            + int(demand["burst_index"])
        ) % channels
        coordinate_index = burst_number
    elif policy == "bank_aware":
        natural_bank = (
            burst_number // G10_BURST_COLUMNS
        ) % G10_BANKS
        channel = (natural_bank + int(demand["tile_id"])) % channels
        coordinate_index = burst_number
    else:
        raise ValueError(f"unknown G10 mapping policy: {policy}")
    column = coordinate_index % G10_BURST_COLUMNS
    after_column = coordinate_index // G10_BURST_COLUMNS
    bank = after_column % G10_BANKS
    after_bank = after_column // G10_BANKS
    rank = after_bank % G10_RANKS
    row = (after_bank // G10_RANKS) % G10_ROWS
    return channel, rank, bank, row, column


def _classify_mapping_policy(
    bursts: dict[tuple[int, int, int], dict[str, int | str]],
    demands: dict[int, dict[str, int | str]],
    channels: int,
) -> tuple[tuple[str, ...], int]:
    observations = [
        (demands[request_id], burst)
        for (traffic_class, request_id, _burst_index), burst in bursts.items()
        if traffic_class == 0
    ]
    if not observations:
        return (), 0
    matching = tuple(
        policy
        for policy in MAPPING_POLICIES
        if all(
            tuple(
                int(burst[key])
                for key in ("channel", "rank", "bank", "row", "column")
            )
            == _mapping_coordinate(policy, demand, burst, channels)
            for demand, burst in observations
        )
    )
    return matching, len(observations)


def _validate_native_lifecycle(
    mapping_rows: list[dict[str, int | str]],
    dram_rows: list[dict[str, int | str]],
    bursts: dict[tuple[int, int, int], dict[str, int | str]],
    backend: dict[str, Any],
) -> tuple[
    dict[str, set[tuple[int, int]]],
    dict[tuple[int, int, int], int],
]:
    mappings = {
        (int(key[0]), int(key[1]), int(key[2]), int(key[3])): row
        for key, row in _unique(
            mapping_rows,
            (
                "traffic_class",
                "request_id",
                "internal_burst_index",
                "native_index",
            ),
            "mapping identity",
        ).items()
    }
    groups: dict[tuple[int, int, int], list[dict[str, int | str]]] = {}
    demand_coordinates: set[tuple[int, int, int, int, int]] = set()
    for key, row in mappings.items():
        traffic_class, request_id, burst_index, native_index = key
        burst = bursts.get((traffic_class, request_id, burst_index))
        if (
            burst is None
            or int(row["native_count"]) <= 0
            or row["logical_line_address_bytes"]
            != int(burst["address_bytes"]) + 64 * native_index
            or row["channel"] != burst["channel"]
            or row["rank"] != burst["rank"]
            or row["bank"] != burst["bank"]
            or row["row"] != burst["row"]
            or int(row["channel"]) >= backend["channels"]
            or int(row["rank"]) >= G10_RANKS
            or int(row["bank"]) >= G10_BANKS
            or int(row["row"]) >= G10_ROWS
            or int(row["native_column"]) >= G10_NATIVE_COLUMNS
        ):
            raise ValueError("orphan or inconsistent G10 native mapping")
        group_key = (traffic_class, request_id, burst_index)
        groups.setdefault(group_key, []).append(row)
        coordinate = (
            int(row["channel"]),
            int(row["rank"]),
            int(row["bank"]),
            int(row["row"]),
            int(row["native_column"]),
        )
        if traffic_class == 0:
            if coordinate in demand_coordinates:
                raise ValueError("colliding G10 demand native mapping")
            demand_coordinates.add(coordinate)
        if native_index >= int(row["native_count"]):
            raise ValueError("G10 native mapping index exceeds count")
    for key, group in groups.items():
        counts = {int(row["native_count"]) for row in group}
        if len(counts) != 1 or {
            int(row["native_index"]) for row in group
        } != set(range(next(iter(counts)))):
            raise ValueError(f"G10 native mapping count mismatch: {key}")
    if set(groups) != set(bursts):
        raise ValueError("G10 native mapping burst coverage mismatch")

    native_events: dict[int, list[dict[str, int | str]]] = {}
    previous_cycle = -1
    clock_keys = {domain: set() for domain in DOMAINS}
    for row in dram_rows:
        cycle = int(row["dram_cycle"])
        if cycle < previous_cycle:
            raise ValueError("G10 DRAM lifecycle cycles are not monotonic")
        previous_cycle = cycle
        native_events.setdefault(
            int(row["native_transaction_id"]), []
        ).append(row)
        clock_keys["dram"].add(_clock_key(row, "dram_cycle"))
    if len(native_events) != len(mappings):
        raise ValueError("G10 native lifecycle cardinality mismatch")
    schedule_count = 0
    conflict_count = 0
    used_mappings: set[tuple[int, int, int, int]] = set()
    burst_completion: dict[tuple[int, int, int], int] = {}
    for rows in native_events.values():
        if [row["event"] for row in rows] != [
            "issue",
            "schedule",
            "callback",
        ]:
            raise ValueError("G10 native lifecycle order mismatch")
        issue, schedule, callback = rows
        identity = (
            int(issue["traffic_class"]),
            int(issue["request_id"]),
            int(issue["internal_burst_index"]),
            int(issue["native_index"]),
        )
        mapping = mappings.get(identity)
        invariant_columns = (
            "epoch",
            "request_id",
            "internal_burst_index",
            "native_index",
            "traffic_class",
            "dram_address_bytes",
            "channel",
        )
        if (
            mapping is None
            or any(
                row[column] != issue[column]
                for row in (schedule, callback)
                for column in invariant_columns
            )
            or issue["dram_address_bytes"] != mapping["dram_address_bytes"]
            or issue["channel"] != mapping["channel"]
            or schedule["rank"] != mapping["rank"]
            or schedule["bankgroup"] != 0
            or schedule["bank"] != mapping["bank"]
            or schedule["target_row"] != mapping["row"]
            or any(
                row[column] != -1
                for row in (issue, callback)
                for column in (
                    "rank",
                    "bankgroup",
                    "bank",
                    "target_row",
                    "open_row",
                )
            )
            or issue["open_valid"] != 0
            or issue["first_conflict"] != 0
            or callback["open_valid"] != 0
            or callback["first_conflict"] != 0
            or int(schedule["channel"]) >= backend["channels"]
            or min(
                int(schedule["rank"]),
                int(schedule["bankgroup"]),
                int(schedule["bank"]),
                int(schedule["target_row"]),
            )
            < 0
            or schedule["open_valid"] not in (0, 1)
            or schedule["first_conflict"] not in (0, 1)
            or (
                schedule["open_valid"] == 0
                and schedule["open_row"] != -1
            )
            or (
                schedule["open_valid"] == 1
                and int(schedule["open_row"]) < 0
            )
            or bool(schedule["first_conflict"])
            != (
                bool(schedule["open_valid"])
                and schedule["open_row"] != schedule["target_row"]
            )
        ):
            raise ValueError("G10 native lifecycle semantics mismatch")
        used_mappings.add(identity)
        burst_key = identity[:3]
        burst_completion[burst_key] = max(
            burst_completion.get(burst_key, 0),
            int(callback["time_fs"]),
        )
        schedule_count += 1
        conflict_count += int(schedule["first_conflict"])
    if (
        used_mappings != set(mappings)
        or schedule_count != backend["scheduler_measured_transactions"]
        or conflict_count != backend["measured_bank_conflicts"]
    ):
        raise ValueError("G10 scheduler summary differs from raw evidence")
    if set(burst_completion) != set(groups):
        raise ValueError("G10 native completion burst coverage mismatch")
    return clock_keys, burst_completion


def _validate_linked_hit_coverage(
    demands: dict[int, dict[str, int | str]],
    responses: dict[int, dict[str, int | str]],
    bursts: dict[tuple[int, int, int], dict[str, int | str]],
    burst_completion: dict[tuple[int, int, int], int],
    topology: str,
) -> None:
    if topology == "direct":
        return
    prefetches: dict[
        tuple[int, int, int], list[tuple[dict[str, int | str], int]]
    ] = {}
    for key, burst in bursts.items():
        if key[0] != 1:
            continue
        completion_time = burst_completion.get(key)
        if completion_time is None:
            raise ValueError("G10 prefetch burst lacks native completion")
        range_key = (
            int(burst["address_bytes"]),
            int(burst["length_bytes"]),
            int(burst["operation"]),
        )
        prefetches.setdefault(range_key, []).append(
            (burst, completion_time)
        )
    for request_id, demand in demands.items():
        count = (int(demand["length_bytes"]) + 127) // 128
        for burst_index in range(count):
            if (0, request_id, burst_index) in bursts:
                continue
            length = min(
                128,
                int(demand["length_bytes"]) - 128 * burst_index,
            )
            range_key = (
                int(demand["address_bytes"]) + 128 * burst_index,
                length,
                int(demand["operation"]),
            )
            if not any(
                int(prefetch["time_fs"]) <= int(demand["time_fs"])
                and completion_time
                <= int(responses[request_id]["time_fs"])
                for prefetch, completion_time in prefetches.get(
                    range_key, []
                )
            ):
                raise ValueError(
                    "G10 linked demand omission lacks completed "
                    "prefetch coverage"
                )


def _validate_occupancy(
    rows: Iterable[dict[str, int | str]],
) -> tuple[
    dict[str, set[tuple[int, int]]],
    dict[str, dict[tuple[int, int], int]],
    int,
]:
    clock_keys = {domain: set() for domain in DOMAINS}
    phases = {domain: {} for domain in DOMAINS}
    seen: set[tuple[str, int]] = set()
    count = 0
    for row in rows:
        identity = str(row["domain"]), int(row["edge_index"])
        if (
            identity in seen
            or row["run_phase"] not in (4, 5, 6, 7)
            or row["credits_balanced"] not in (0, 1)
            or row["transport_empty"] not in (0, 1)
        ):
            raise ValueError("G10 occupancy sample mismatch")
        seen.add(identity)
        key = _clock_key(row, "edge_index")
        clock_keys[identity[0]].add(key)
        phases[identity[0]][key] = int(row["run_phase"])
        count += 1
    if count == 0:
        raise ValueError("G10 occupancy evidence is empty")
    return clock_keys, phases, count


def _validate_queue(
    rows: Iterable[dict[str, int | str]],
    *,
    epoch: int,
    topology: str,
    bursts: dict[tuple[int, int, int], dict[str, int | str]] | None,
    warmup_clock_phases: dict[tuple[int, int], int] | None = None,
) -> tuple[
    dict[str, set[tuple[int, int]]],
    dict[str, dict[tuple[int, int], int]],
    int,
    int,
    int,
    int,
    int,
]:
    domain = "main" if topology == "direct" else "memory"
    clock_keys = {item: set() for item in DOMAINS}
    phases = {item: {} for item in DOMAINS}
    lifecycles: dict[tuple[int, int], list[dict[str, int | str]]] = {}
    edge_state: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    policy_ids: set[int] = set()
    count = 0
    contention = 0
    distinct_priority_contention = 0
    peak_occupancy = 0
    active: list[dict[str, int | str]] = []
    for row in rows:
        key = (
            int(row["traffic_class"]),
            int(row["request_id"]),
        )
        event = str(row["event"])
        accept_fire = int(row["accept_fire"])
        select_fire = int(row["select_fire"])
        before = int(row["occupancy_before"])
        after = int(row["occupancy_after"])
        eligible = int(row["eligible_count"])
        canonical = _clock_key(row, "domain_cycle")
        state = (before, after, accept_fire, select_fire)
        peak_occupancy = max(peak_occupancy, before, after)
        if (
            int(row["epoch"]) != epoch
            or int(row["traffic_class"]) not in (0, 1)
            or int(row["policy_id"]) not in (0, 1, 2)
            or accept_fire not in (0, 1)
            or select_fire not in (0, 1)
            or after != before + accept_fire - select_fire
            or eligible != before
            or event == "accept" and accept_fire != 1
            or event == "select" and select_fire != 1
            or canonical in edge_state and edge_state[canonical] != state
            or int(row["run_phase"])
            not in ((2,) if epoch == 0 else (4, 5, 6, 7))
        ):
            raise ValueError("G10 queue transition mismatch")
        edge_state[canonical] = state
        policy_ids.add(int(row["policy_id"]))
        if event == "accept":
            if (
                int(row["accepted_rtl_cycle"]) != int(row["rtl_cycle"])
                or int(row["selected_age"]) != 0
                or int(row["index"]) != before - select_fire
                or int(row["priority"])
                != int(row["external_burst_index"])
                or len(active) != before - select_fire
            ):
                raise ValueError("G10 queue acceptance semantics mismatch")
            active.append(row)
        else:
            if (
                before == 0
                or int(row["index"]) >= before
                or int(row["rtl_cycle"])
                - int(row["accepted_rtl_cycle"])
                != int(row["selected_age"])
                or len(active) != before
            ):
                raise ValueError("G10 queue selection semantics mismatch")
            policy_id = int(row["policy_id"])
            if policy_id == 0:
                expected_index = 0
            elif policy_id == 1:
                expected_index = min(
                    range(len(active)),
                    key=lambda index: (
                        int(active[index]["accepted_rtl_cycle"]),
                        int(active[index]["request_id"]),
                    ),
                )
            else:
                expected_index = min(
                    range(len(active)),
                    key=lambda index: (
                        -int(active[index]["priority"]),
                        int(active[index]["accepted_rtl_cycle"]),
                        int(active[index]["request_id"]),
                    ),
                )
            selected = active[int(row["index"])]
            if (
                int(row["index"]) != expected_index
                or selected["request_id"] != row["request_id"]
                or selected["traffic_class"] != row["traffic_class"]
                or selected["sequence_id"] != row["sequence_id"]
                or selected["external_burst_index"]
                != row["external_burst_index"]
            ):
                raise ValueError("G10 queue provider selection mismatch")
            if eligible > 1:
                contention += 1
                if len(
                    {int(entry["priority"]) for entry in active}
                ) > 1:
                    distinct_priority_contention += 1
            active.pop(int(row["index"]))
        if warmup_clock_phases is not None:
            if warmup_clock_phases.get(canonical) != int(row["run_phase"]):
                raise ValueError("G10 warmup queue clock join mismatch")
        else:
            clock_keys[domain].add(canonical)
            phases[domain][canonical] = int(row["run_phase"])
        lifecycles.setdefault(key, []).append(row)
        count += 1
    if not lifecycles:
        raise ValueError("G10 queue evidence is empty")
    if active:
        raise ValueError("G10 queue evidence leaves live entries")
    for key, events in lifecycles.items():
        if [row["event"] for row in events] != ["accept", "select"]:
            raise ValueError("G10 queue lifecycle order mismatch")
        accept, select = events
        if (
            accept["sequence_id"] != select["sequence_id"]
            or accept["external_burst_index"]
            != select["external_burst_index"]
            or accept["accepted_rtl_cycle"]
            != select["accepted_rtl_cycle"]
            or accept["priority"] != select["priority"]
            or accept["policy_id"] != select["policy_id"]
        ):
            raise ValueError("G10 queue lifecycle semantics mismatch")
        if bursts is not None:
            matching = [
                burst
                for burst_key, burst in bursts.items()
                if burst_key[:2] == key
            ]
            if not matching or any(
                select["sequence_id"] != burst["sequence_id"]
                for burst in matching
            ):
                raise ValueError("G10 queue/burst coverage mismatch")
    if len(policy_ids) != 1:
        raise ValueError("G10 queue policy identity mismatch")
    if bursts is not None and set(lifecycles) != {
        key[:2] for key in bursts
    }:
        raise ValueError("G10 queue/burst coverage mismatch")
    return (
        clock_keys,
        phases,
        count,
        contention,
        distinct_priority_contention,
        next(iter(policy_ids)),
        peak_occupancy,
    )


def _validate_prefetch(
    rows: Iterable[dict[str, int | str]],
    *,
    epoch: int,
) -> tuple[
    dict[str, set[tuple[int, int]]],
    dict[str, dict[tuple[int, int], int]],
    dict[str, int],
    dict[str, int] | None,
]:
    rows = list(rows)
    clock_keys = {item: set() for item in DOMAINS}
    phases = {item: {} for item in DOMAINS}
    counts: Counter[str] = Counter()
    if not rows:
        return clock_keys, phases, {}
    pending: list[dict[str, int | str]] = []
    accepted_candidates: Counter[tuple[int, ...]] = Counter()
    issues: Counter[tuple[int, ...]] = Counter()
    fills: Counter[tuple[int, ...]] = Counter()
    useful = 0
    wasted = 0
    request_ids: dict[int, tuple[int, ...]] = {}
    identity_columns = (
        "rtl_cycle",
        "epoch",
        "stream_id",
        "tile_id",
        "address_bytes",
        "length_bytes",
        "line_index",
        "buffer_operation",
        "external_deduplicate",
    )

    def line_identity(row: dict[str, int | str]) -> tuple[int, ...]:
        return tuple(
            int(row[column])
            for column in (
                "stream_id",
                "tile_id",
                "address_bytes",
                "length_bytes",
                "line_index",
            )
        )

    for row in rows:
        event = str(row["event"])
        operation = int(row["buffer_operation"])
        booleans = tuple(
            int(row[column])
            for column in (
                "request_id_valid",
                "demand_request_valid",
                "accepted",
                "deduplicated",
                "no_slot",
                "invalid",
                "hit",
                "joined",
                "miss",
                "useful",
                "id_exhausted",
                "drain_violation",
                "external_deduplicate",
            )
        )
        key = _clock_key(row, "domain_cycle")
        if (
            int(row["epoch"]) != epoch
            or operation not in (0, 1, 2, 3)
            or any(value not in (0, 1) for value in booleans)
            or int(row["run_phase"])
            not in ((2,) if epoch == 0 else (4, 5, 6, 7))
        ):
            raise ValueError("G10 prefetch row semantics mismatch")
        clock_keys["memory"].add(key)
        phases["memory"][key] = int(row["run_phase"])
        counts[event] += 1
        if event == "command":
            if any(
                int(row[column]) != 0
                for column in (
                    "accepted",
                    "deduplicated",
                    "no_slot",
                    "invalid",
                    "hit",
                    "joined",
                    "miss",
                    "useful",
                    "drain_violation",
                    "wasted_lines",
                )
            ):
                raise ValueError("G10 prefetch command carries result state")
            pending.append(row)
            continue
        if event == "issue":
            if (
                row["request_id_valid"] != 1
                or row["demand_request_valid"] != 0
                or operation != 0
                or any(booleans[2:12])
                or int(row["request_id"]) in request_ids
            ):
                raise ValueError("G10 prefetch issue semantics mismatch")
            identity = line_identity(row)
            request_ids[int(row["request_id"])] = identity
            issues[identity] += 1
            continue
        if not pending:
            raise ValueError("G10 prefetch result lacks command")
        command = pending.pop(0)
        if any(row[column] != command[column] for column in identity_columns):
            raise ValueError("G10 prefetch command/result identity mismatch")
        if row["request_id_valid"] != command["request_id_valid"]:
            raise ValueError("G10 prefetch request identity mismatch")
        if row["invalid"] != 0 or row["drain_violation"] != 0:
            raise ValueError("G10 prefetch correctness result mismatch")
        outcomes = sum(
            int(row[column])
            for column in (
                "accepted",
                "deduplicated",
                "no_slot",
                "id_exhausted",
            )
        )
        if operation == 0:
            if outcomes != 1:
                raise ValueError("G10 prefetch candidate outcome mismatch")
            if row["accepted"] == 1:
                accepted_candidates[line_identity(row)] += 1
                wasted += int(row["wasted_lines"])
        elif operation == 1:
            if (
                sum(int(row[column]) for column in ("hit", "joined", "miss"))
                != 1
                or row["accepted"] != 0
            ):
                raise ValueError("G10 prefetch demand outcome mismatch")
            useful += int(row["useful"])
        elif operation == 2:
            if row["accepted"] != 1 or outcomes != 1:
                raise ValueError("G10 prefetch fill outcome mismatch")
            if request_ids.get(int(row["request_id"])) != line_identity(row):
                raise ValueError("G10 prefetch fill lacks issue identity")
            fills[line_identity(row)] += 1
            useful += int(row["useful"])
        else:
            if (
                row["accepted"] != 1
                or outcomes != 1
                or row["request_id_valid"] != 0
            ):
                raise ValueError("G10 prefetch drain outcome mismatch")
            wasted += int(row["wasted_lines"])
    if pending:
        raise ValueError("G10 prefetch command lacks result")
    if epoch == 1 and (
        accepted_candidates != issues
        or accepted_candidates != fills
        or sum(accepted_candidates.values()) != useful + wasted
        or counts["result"] != counts["command"]
        or counts["result"] == 0
    ):
        raise ValueError("G10 prefetch lifecycle conservation mismatch")
    return clock_keys, phases, dict(counts)


def _validate_link(
    rows: Iterable[dict[str, int | str]],
    *,
    epoch: int,
    topology: str,
    expected_packets_per_direction: int,
    clock_phases: dict[tuple[int, int], int] | None = None,
) -> tuple[
    dict[str, set[tuple[int, int]]],
    dict[str, dict[tuple[int, int], int]],
    dict[str, int],
]:
    rows = list(rows)
    clock_keys = {item: set() for item in DOMAINS}
    phases = {item: {} for item in DOMAINS}
    if topology == "direct":
        if rows:
            raise ValueError("G10 direct topology contains link events")
        return clock_keys, phases, {}, None
    if not rows:
        raise ValueError("G10 linked topology lacks link events")

    counts: Counter[str] = Counter()
    lifecycles: dict[
        tuple[int, int, int],
        list[dict[str, int | str]],
    ] = {}
    state_groups: dict[
        tuple[int, int, int],
        list[dict[str, int | str]],
    ] = {}
    config: tuple[int, ...] | None = None
    previous_cycle = -1
    for row in rows:
        event = str(row["event"])
        cycle = int(row["link_cycle"])
        direction = int(row["direction"])
        lane = int(row["lane"])
        row_config = tuple(
            int(row[column])
            for column in (
                "link_count",
                "link_width_bits",
                "fixed_latency_cycles",
                "fifo_depth",
                "credit_depth",
                "credit_return_cycles",
            )
        )
        (
            link_count,
            width_bits,
            _fixed_latency,
            fifo_depth,
            credit_depth,
            _credit_return,
        ) = row_config
        key = _clock_key(row, "link_cycle")
        if (
            int(row["epoch"]) != epoch
            or cycle < previous_cycle
            or direction not in (0, 1)
            or link_count not in (1, 2, 4)
            or lane >= link_count
            or lane
            != int(row["transport_ordinal"]) % link_count
            or width_bits not in (32, 64, 128, 256)
            or fifo_depth <= 0
            or credit_depth <= 0
            or credit_depth > fifo_depth
            or int(row["wire_bytes"]) <= 0
            or int(row["beat_count"])
            != (
                int(row["wire_bytes"]) + width_bits // 8 - 1
            )
            // (width_bits // 8)
            or int(row["crc_bad"]) not in (0, 1)
            or int(row["credits_before"]) > credit_depth
            or int(row["credits_after"]) > credit_depth
            or int(row["rx_fifo_before"]) > fifo_depth
            or int(row["rx_fifo_after"]) > fifo_depth
            or int(row["run_phase"])
            not in ((2,) if epoch == 0 else (4, 5, 6, 7))
        ):
            raise ValueError("G10 link row semantics mismatch")
        if config is None:
            config = row_config
        elif config != row_config:
            raise ValueError("G10 link configuration is not stable")
        if clock_phases is not None:
            if clock_phases.get(key) != int(row["run_phase"]):
                raise ValueError("G10 warmup link clock join mismatch")
        else:
            clock_keys["link"].add(key)
            phases["link"][key] = int(row["run_phase"])
        previous_cycle = cycle
        counts[event] += 1
        lifecycle_key = (
            direction,
            lane,
            int(row["transport_ordinal"]),
        )
        lifecycles.setdefault(lifecycle_key, []).append(row)
        state_groups.setdefault((cycle, direction, lane), []).append(row)

    assert config is not None
    link_count, _, fixed_latency, fifo_depth, credit_depth, credit_return = (
        config
    )
    previous_state: dict[tuple[int, int], tuple[int, int]] = {}
    for (_cycle, direction, lane), group in state_groups.items():
        states = {
            (
                int(row["credits_before"]),
                int(row["credits_after"]),
                int(row["rx_fifo_before"]),
                int(row["rx_fifo_after"]),
            )
            for row in group
        }
        events = Counter(str(row["event"]) for row in group)
        if (
            len(states) != 1
            or any(count != 1 for count in events.values())
        ):
            raise ValueError("G10 link edge state is ambiguous")
        credits_before, credits_after, fifo_before, fifo_after = next(
            iter(states)
        )
        if (
            credits_after
            != credits_before
            - events["debit"]
            + events["credit_return"]
            or fifo_after
            != fifo_before
            + events["rx_enqueue"]
            - events["rx_dequeue"]
        ):
            raise ValueError("G10 link state transition mismatch")
        lane_key = (direction, lane)
        if (
            lane_key in previous_state
            and previous_state[lane_key]
            != (credits_before, fifo_before)
        ):
            raise ValueError("G10 link state continuity mismatch")
        previous_state[lane_key] = (credits_after, fifo_after)

    packet_counts = Counter()
    observed_lanes = {0: set(), 1: set()}
    for (direction, lane, _ordinal), events in lifecycles.items():
        debit = [row for row in events if row["event"] == "debit"]
        beats = [row for row in events if row["event"] == "beat"]
        enqueue = [
            row for row in events if row["event"] == "rx_enqueue"
        ]
        dequeue = [
            row for row in events if row["event"] == "rx_dequeue"
        ]
        returned = [
            row for row in events if row["event"] == "credit_return"
        ]
        identity_columns = (
            "epoch",
            "direction",
            "lane",
            "request_id",
            "sequence_id",
            "transport_ordinal",
            "payload_bytes",
            "wire_bytes",
            "crc_bad",
            "beat_count",
        )
        identity = {
            tuple(row[column] for column in identity_columns)
            for row in events
        }
        if (
            len(debit) != 1
            or not beats
            or len(enqueue) != 1
            or len(dequeue) != 1
            or len(returned) != 1
            or len(identity) != 1
            or [int(row["beat_index"]) for row in beats]
            != list(range(int(debit[0]["beat_count"])))
            or int(debit[0]["link_cycle"])
            > int(beats[0]["link_cycle"])
            or int(enqueue[0]["link_cycle"])
            - int(beats[-1]["link_cycle"])
            != max(1, fixed_latency)
            or int(dequeue[0]["link_cycle"])
            < int(enqueue[0]["link_cycle"])
            or int(returned[0]["link_cycle"])
            - int(dequeue[0]["link_cycle"])
            != credit_return
        ):
            raise ValueError("G10 link packet lifecycle mismatch")
        packet_counts[direction] += 1
        observed_lanes[direction].add(lane)
    if (
        packet_counts
        != Counter(
            {
                0: expected_packets_per_direction,
                1: expected_packets_per_direction,
            }
        )
        or (
            epoch == 1
            and any(
                observed_lanes[direction] != set(range(link_count))
                for direction in (0, 1)
            )
        )
        or any(
            state != (credit_depth, 0)
            for state in previous_state.values()
        )
    ):
        raise ValueError("G10 link packet conservation mismatch")
    return (
        clock_keys,
        phases,
        dict(counts),
        dict(
            zip(
                (
                    "link_count",
                    "link_width_bits",
                    "fixed_latency_cycles",
                    "fifo_depth",
                    "credit_depth",
                    "credit_return_cycles",
                ),
                config,
                strict=True,
            )
        ),
    )


def _merge_clock_keys(
    target: dict[str, set[tuple[int, int]]],
    source: dict[str, set[tuple[int, int]]],
) -> None:
    for domain in DOMAINS:
        target[domain].update(source[domain])


def _validate_clocks(
    rows: Iterable[dict[str, int | str]],
    warmup_state: dict[str, tuple[int, int]],
    required: dict[str, set[tuple[int, int]]],
    required_phases: dict[str, dict[tuple[int, int], int]],
    periods: dict[str, int],
) -> tuple[dict[str, int], dict[str, tuple[int, int]]]:
    state = dict(warmup_state)
    counts = {domain: 0 for domain in DOMAINS}
    for row in rows:
        domain = str(row["domain"])
        index = int(row["edge_index"])
        time_fs = int(row["time_fs"])
        previous = state[domain]
        if (
            index != previous[0] + 1
            or time_fs - previous[1] != periods[domain]
            or row["run_phase"] not in (4, 5, 6, 7)
        ):
            raise ValueError("G10 measured clock sequence mismatch")
        key = (time_fs, index)
        if (
            key in required_phases[domain]
            and row["run_phase"] != required_phases[domain][key]
        ):
            raise ValueError("G10 occupancy/clock phase mismatch")
        state[domain] = (index, time_fs)
        required[domain].discard(key)
        counts[domain] += 1
    if any(required[domain] for domain in DOMAINS):
        missing = {
            domain: len(required[domain])
            for domain in DOMAINS
            if required[domain]
        }
        raise ValueError(
            "G10 lifecycle event lacks its canonical clock edge: "
            f"{missing}"
        )
    if any(count == 0 for count in counts.values()):
        raise ValueError("G10 measured clock domain is empty")
    return counts, state


def _reset_schedule(
    backend: dict[str, Any],
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    periods = {
        "main": backend["main_period_fs"],
        "link": backend["link_period_fs"],
        "memory": backend["memory_period_fs"],
        "dram": backend["dram_period_fs"],
    }
    phases = {
        "main": backend["main_phase_fs"],
        "link": backend["link_phase_fs"],
        "memory": backend["memory_phase_fs"],
        "dram": backend["dram_phase_fs"],
    }
    reset_release = max(
        phases[domain] + 3 * periods[domain]
        for domain in ("main", "link", "memory")
    )
    baselines: dict[str, int] = {}
    first_active: dict[str, int] = {}
    for domain in DOMAINS:
        if reset_release < phases[domain]:
            count = 0
        else:
            count = (
                (reset_release - phases[domain]) // periods[domain] + 1
            )
        baselines[domain] = count
        first_active[domain] = phases[domain] + count * periods[domain]
    return baselines, first_active, periods


def _validate_clock_aggregates(
    backend: dict[str, Any],
    baselines: dict[str, int],
    warmup_state: dict[str, tuple[int, int]],
    final_state: dict[str, tuple[int, int]],
) -> None:
    summary_keys = {
        "main": "main_cycles",
        "link": "link_cycles",
        "memory": "memory_cycles",
        "dram": "final_dram_cycle",
    }
    if any(
        backend[summary_keys[domain]]
        != baselines[domain] + final_state[domain][0] + 1
        for domain in DOMAINS
    ):
        raise ValueError("G10 final clock aggregate differs from raw evidence")
    if (
        backend["warmup_boundary_dram_cycle"]
        != baselines["dram"] + warmup_state["dram"][0] + 1
    ):
        raise ValueError(
            "G10 warmup boundary aggregate differs from raw evidence"
        )


def validate_qp_factor(
    raw_report: dict[str, Any],
    expected_policy: str,
) -> dict[str, Any]:
    """Fail closed unless one QP child identifies its queue policy."""

    policy_ids = {"fifo": 0, "age_aware_fifo": 1, "priority": 2}
    if expected_policy not in policy_ids:
        raise ValueError("unknown G10 QP policy")
    contention = raw_report.get("measured_queue_contention_selections")
    distinct = raw_report.get(
        "measured_queue_distinct_priority_contention_selections"
    )
    observed_policy = raw_report.get("measured_queue_policy_id")
    if observed_policy != policy_ids[expected_policy]:
        raise ValueError("G10 QP elaborated policy identity mismatch")
    if not isinstance(contention, int) or contention < 1:
        raise ValueError("G10 QP lacks a measured contention selection")
    if expected_policy == "priority" and (
        not isinstance(distinct, int) or distinct < 1
    ):
        raise ValueError(
            "G10 priority QP lacks distinct-priority contention"
        )
    return {
        "schema_version": "varp.g10.qp-factor-proof.v1",
        "policy": expected_policy,
        "policy_id": observed_policy,
        "contention_selections": contention,
        "distinct_priority_contention_selections": distinct,
        "valid": True,
    }


def validate_qd_factor(
    raw_report: dict[str, Any],
    expected_depth: int,
) -> dict[str, Any]:
    """Fail closed unless queue events respect the elaborated QD."""

    if isinstance(expected_depth, bool) or expected_depth not in (
        4,
        8,
        16,
        32,
    ):
        raise ValueError("unknown G10 QD level")
    observed_depth = raw_report.get("memory_queue_depth")
    events = raw_report.get("measured_queue_events")
    peak = raw_report.get("measured_queue_peak_occupancy")
    if observed_depth != expected_depth:
        raise ValueError("G10 QD elaborated depth mismatch")
    if (
        isinstance(events, bool)
        or not isinstance(events, int)
        or events <= 0
        or isinstance(peak, bool)
        or not isinstance(peak, int)
        or peak <= 0
        or peak > expected_depth
    ):
        raise ValueError("G10 QD lacks bounded measured queue evidence")
    return {
        "schema_version": "varp.g10.qd-factor-validation.v1",
        "memory_queue_depth": observed_depth,
        "measured_queue_events": events,
        "measured_queue_peak_occupancy": peak,
        "valid": True,
    }


def validate_c_factor(
    raw_report: dict[str, Any],
    expected_channels: int,
) -> dict[str, Any]:
    """Fail closed unless one direct-DDR C child uses every channel."""

    if isinstance(expected_channels, bool) or expected_channels not in (
        1,
        2,
        4,
    ):
        raise ValueError("unknown G10 C level")
    transactions = raw_report.get("measured_channel_transactions")
    schedules = raw_report.get("measured_channel_schedules")
    if (
        raw_report.get("topology") != "direct"
        or raw_report.get("channels") != expected_channels
    ):
        raise ValueError("G10 C topology or channel identity mismatch")
    if (
        not isinstance(transactions, list)
        or not isinstance(schedules, list)
        or len(transactions) != expected_channels
        or schedules != transactions
        or any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
            for value in transactions
        )
    ):
        raise ValueError("G10 C lacks active-channel transaction coverage")
    return {
        "schema_version": "varp.g10.c-factor-validation.v1",
        "channels": expected_channels,
        "measured_channel_transactions": transactions,
        "valid": True,
    }


def validate_cr_factor(
    raw_report: dict[str, Any],
    expected_numerator: int,
    expected_denominator: int,
) -> dict[str, Any]:
    """Validate one rational consumer-rate CR cell."""

    if (
        isinstance(expected_numerator, bool)
        or isinstance(expected_denominator, bool)
        or (expected_numerator, expected_denominator)
        not in ((3, 2), (16, 1), (48, 1))
    ):
        raise ValueError("unknown G10 CR level")
    if (
        raw_report.get("consumer_numerator") != expected_numerator
        or raw_report.get("consumer_denominator") != expected_denominator
        or raw_report.get("consumer_fifo_depth") != 16
        or raw_report.get("reorder_depth") != 16
    ):
        raise ValueError("G10 CR elaborated configuration mismatch")
    if raw_report.get("measured_consumer_events") != raw_report.get(
        "measured_requests"
    ):
        raise ValueError("G10 CR lacks complete consumer lifecycle evidence")
    return {
        "schema_version": "varp.g10.cr-factor-validation.v1",
        "consumer_numerator": expected_numerator,
        "consumer_denominator": expected_denominator,
        "consumer_fifo_depth": 16,
        "measured_consumer_events": raw_report["measured_consumer_events"],
        "valid": True,
    }


def validate_p_factor(
    raw_report: dict[str, Any],
    expected_policy: str,
    *,
    distance_tiles: int | None = None,
) -> dict[str, Any]:
    """Validate one P policy identity and its conserved event population."""

    identities = {
        "none": (0, 0, 0),
        "sequential_next_tile": (1, 1, 2),
        "adaptive_threshold": (3, 1, 2),
    }
    if expected_policy == "fixed_distance":
        if (
            isinstance(distance_tiles, bool)
            or distance_tiles not in (2, 4, 8)
        ):
            raise ValueError("invalid G10 fixed-distance P level")
        expected = (2, distance_tiles, 2)
    else:
        if distance_tiles is not None or expected_policy not in identities:
            raise ValueError("unknown G10 P level")
        expected = identities[expected_policy]
    observed = (
        raw_report.get("prefetch_policy_id"),
        raw_report.get("prefetch_distance_tiles"),
        raw_report.get("double_buffer_depth"),
    )
    if observed != expected:
        raise ValueError("G10 P elaborated configuration mismatch")
    counts = raw_report.get("measured_prefetch_event_counts")
    if not isinstance(counts, dict):
        raise ValueError("G10 P event counts are not closed")
    if expected_policy == "none":
        if counts:
            raise ValueError("G10 none P contains prefetch events")
    elif (
        set(counts) != {"command", "result", "issue"}
        or counts["command"] != counts["result"]
        or counts["command"] <= 0
        or counts["issue"] <= 0
    ):
        raise ValueError("G10 enabled P lacks conserved measured events")
    return {
        "schema_version": "varp.g10.p-factor-validation.v1",
        "prefetch_policy": expected_policy,
        "prefetch_distance_tiles": expected[1],
        "double_buffer_depth": expected[2],
        "measured_prefetch_event_counts": counts,
        "valid": True,
    }


def validate_s_factor(
    project_root: Path,
    raw_report: dict[str, Any],
    expected_structure: str,
) -> dict[str, Any]:
    """Validate one atomic A--E structure preset from raw execution."""

    presets = {
        "A": ("direct", 1, 0, "none"),
        "B": ("direct", 4, 0, "none"),
        "C": ("linked", 4, 1, "none"),
        "D": ("linked", 4, 2, "none"),
        "E": ("linked", 4, 2, "sequential_next_tile"),
    }
    if expected_structure not in presets:
        raise ValueError("unknown G10 S level")
    topology, channels, links, prefetch = presets[expected_structure]
    if (
        raw_report.get("topology") != topology
        or raw_report.get("channels") != channels
    ):
        raise ValueError("G10 S topology or channel identity mismatch")
    transactions = raw_report.get("measured_channel_transactions")
    schedules = raw_report.get("measured_channel_schedules")
    if (
        not isinstance(transactions, list)
        or schedules != transactions
        or len(transactions) != channels
        or any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
            for value in transactions
        )
    ):
        raise ValueError("G10 S lacks active-channel transaction coverage")
    if (
        raw_report.get("main_period_fs") != 10_000_000
        or raw_report.get("link_period_fs") != 10_000_000
        or raw_report.get("memory_period_fs") != 10_000_000
        or raw_report.get("dram_period_fs") != 1_250_000
        or any(
            raw_report.get(key) != 0
            for key in (
                "main_phase_fs",
                "link_phase_fs",
                "memory_phase_fs",
                "dram_phase_fs",
            )
        )
    ):
        raise ValueError("G10 S clock anchor mismatch")
    validate_r_factor(project_root, raw_report, 1600)
    validate_qd_factor(raw_report, 8)
    validate_cr_factor(raw_report, 16, 1)
    validate_p_factor(raw_report, prefetch)
    if raw_report.get("measured_queue_policy_id") != 0:
        raise ValueError("G10 S queue anchor is not FIFO")
    matching = raw_report.get("measured_mapping_matching_policies")
    observations = raw_report.get("measured_mapping_observations")
    if (
        not isinstance(matching, list)
        or "linear" not in matching
        or raw_report.get("mapping_policy_id") != 0
        or isinstance(observations, bool)
        or not isinstance(observations, int)
        or observations <= 0
    ):
        raise ValueError("G10 S mapping anchor lacks linear evidence")
    configuration = raw_report.get("measured_link_configuration")
    link_events = raw_report.get("measured_link_event_counts")
    if topology == "direct":
        if configuration is not None or link_events != {}:
            raise ValueError("G10 direct S contains link evidence")
    else:
        expected_link = {
            "link_count": links,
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
        if configuration != expected_link or not isinstance(
            link_events, dict
        ) or not link_events:
            raise ValueError("G10 linked S link anchor mismatch")
    return {
        "schema_version": "varp.g10.s-factor-validation.v1",
        "structure": expected_structure,
        "topology": topology,
        "channels": channels,
        "links": links,
        "mapping_policy": "linear",
        "prefetch_policy": prefetch,
        "double_buffer_depth": 2 if expected_structure == "E" else 0,
        "measured_channel_transactions": transactions,
        "valid": True,
    }


def _require_link_configuration(
    raw_report: dict[str, Any],
) -> dict[str, int]:
    configuration = raw_report.get("measured_link_configuration")
    if (
        raw_report.get("topology") != "linked"
        or not isinstance(configuration, dict)
        or set(configuration)
        != {
            "link_count",
            "link_width_bits",
            "fixed_latency_cycles",
            "fifo_depth",
            "credit_depth",
            "credit_return_cycles",
            "header_bytes",
            "crc_bytes",
            "error_rate_ppm",
            "error_seed",
        }
        or any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in configuration.values()
        )
    ):
        raise ValueError("G10 linked factor lacks a closed configuration")
    return configuration


def validate_l_factor(
    raw_report: dict[str, Any],
    expected_count: int,
    expected_width_bits: int,
) -> dict[str, Any]:
    """Validate one link-count × width L cell."""

    if (
        isinstance(expected_count, bool)
        or expected_count not in (1, 2, 4)
        or isinstance(expected_width_bits, bool)
        or expected_width_bits not in (32, 64, 128, 256)
    ):
        raise ValueError("unknown G10 L level")
    configuration = _require_link_configuration(raw_report)
    if (
        configuration["link_count"] != expected_count
        or configuration["link_width_bits"] != expected_width_bits
    ):
        raise ValueError("G10 L elaborated configuration mismatch")
    return {
        "schema_version": "varp.g10.l-factor-validation.v1",
        "link_count": expected_count,
        "link_width_bits": expected_width_bits,
        "valid": True,
    }


def validate_ll_factor(
    raw_report: dict[str, Any],
    expected_latency_cycles: int,
) -> dict[str, Any]:
    """Validate one fixed-latency LL cell."""

    if (
        isinstance(expected_latency_cycles, bool)
        or expected_latency_cycles not in (1, 2, 4, 8)
    ):
        raise ValueError("unknown G10 LL level")
    configuration = _require_link_configuration(raw_report)
    if configuration["fixed_latency_cycles"] != expected_latency_cycles:
        raise ValueError("G10 LL elaborated latency mismatch")
    return {
        "schema_version": "varp.g10.ll-factor-validation.v1",
        "fixed_latency_cycles": expected_latency_cycles,
        "valid": True,
    }


def validate_lf_factor(
    raw_report: dict[str, Any],
    expected_fifo_depth: int,
) -> dict[str, Any]:
    """Validate one receiver-FIFO LF cell."""

    if (
        isinstance(expected_fifo_depth, bool)
        or expected_fifo_depth not in (2, 4, 8)
    ):
        raise ValueError("unknown G10 LF level")
    configuration = _require_link_configuration(raw_report)
    if (
        configuration["fifo_depth"] != expected_fifo_depth
        or configuration["credit_depth"] != 2
    ):
        raise ValueError("G10 LF elaborated FIFO/credit mismatch")
    return {
        "schema_version": "varp.g10.lf-factor-validation.v1",
        "fifo_depth": expected_fifo_depth,
        "credit_depth": 2,
        "valid": True,
    }


def validate_lr_factor(
    raw_report: dict[str, Any],
    expected_period_fs: int,
) -> dict[str, Any]:
    """Validate one simulated link-clock LR cell."""

    if (
        isinstance(expected_period_fs, bool)
        or expected_period_fs
        not in (20_000_000, 14_000_000, 10_000_000, 7_000_000)
    ):
        raise ValueError("unknown G10 LR level")
    _require_link_configuration(raw_report)
    if raw_report.get("link_period_fs") != expected_period_fs:
        raise ValueError("G10 LR runtime period mismatch")
    return {
        "schema_version": "varp.g10.lr-factor-validation.v1",
        "link_period_fs": expected_period_fs,
        "valid": True,
    }


def validate_r_factor(
    project_root: Path,
    raw_report: dict[str, Any],
    expected_rate_mtps: int,
) -> dict[str, Any]:
    """Bind one R child to its complete registered profile digest."""

    if (
        isinstance(expected_rate_mtps, bool)
        or expected_rate_mtps not in EXPECTED_RATES
    ):
        raise ValueError("unknown G10 R level")
    registry = load_and_validate(project_root)
    profile = next(
        row
        for row in registry["profiles"]
        if row["rate_mtps"] == expected_rate_mtps
    )
    tck_parts = profile["tck_ns"].split(".")
    tck_fs = int(tck_parts[0]) * 1_000_000
    if len(tck_parts) == 2:
        tck_fs += int(tck_parts[1].ljust(6, "0"))
    if (
        raw_report.get("profile_rate_mtps") != expected_rate_mtps
        or raw_report.get("normalized_profile_sha256")
        != profile["sha256"]
        or raw_report.get("dram_period_fs") != tck_fs
    ):
        raise ValueError("G10 R registered profile identity mismatch")
    return {
        "schema_version": "varp.g10.r-factor-validation.v1",
        "profile_rate_mtps": expected_rate_mtps,
        "profile_path": profile["path"],
        "profile_sha256": profile["sha256"],
        "dram_period_fs": tck_fs,
        "shared_geometry": registry["shared"],
        "timing_cycles": profile["timing_cycles"],
        "valid": True,
    }


def validate_mapping_factor(
    raw_report: dict[str, Any],
    expected_policy: str,
) -> dict[str, Any]:
    """Fail closed unless measured coordinates uniquely identify M."""

    if expected_policy not in MAPPING_POLICIES:
        raise ValueError(f"unknown G10 mapping policy: {expected_policy}")
    matching = raw_report.get("measured_mapping_matching_policies")
    policy_ids = {
        "linear": 0,
        "burst_interleaved": 1,
        "output_partition": 2,
        "lane_affine": 3,
        "bank_aware": 4,
    }
    if (
        matching != [expected_policy]
        or raw_report.get("mapping_policy_id") != policy_ids[expected_policy]
    ):
        raise ValueError(
            "G10 M does not uniquely identify the expected mapping policy"
        )
    observations = raw_report.get("measured_mapping_observations")
    if (
        isinstance(observations, bool)
        or not isinstance(observations, int)
        or observations <= 0
    ):
        raise ValueError("G10 M lacks measured mapping observations")
    return {
        "schema_version": "varp.g10.mapping-factor-validation.v1",
        "mapping_policy": expected_policy,
        "mapping_policy_id": policy_ids[expected_policy],
        "measured_mapping_observations": observations,
        "valid": True,
    }


def validate_raw_evidence(
    project_root: Path,
    evidence_root: Path,
) -> dict[str, Any]:
    """Validate one G10 foundation run without trusting aggregate counters."""

    registry = _load_registry(project_root)
    backend = _load_backend(evidence_root)
    unsigned = re.compile(registry["integer_lexeme"])
    signed = re.compile(registry["signed_integer_lexeme"])
    schemas = registry["ledgers"]
    baselines, first_active, periods = _reset_schedule(backend)

    def read(name: str) -> Iterator[dict[str, int | str]]:
        return _rows(
            evidence_root,
            name,
            schemas[name],
            unsigned,
            signed,
        )

    warmup_rows = list(read("warmup_events.csv"))
    demand_rows = list(read("demand_ledger.csv"))
    burst_rows = list(read("burst_events.csv"))
    mapping_rows = list(read("mapping_events.csv"))
    dram_rows = list(read("dram_events.csv"))
    response_rows = list(read("response_events.csv"))
    consumer_rows = list(read("consumer_events.csv"))
    queue_warmup_rows = list(read("queue_warmup_events.csv"))
    queue_rows = list(read("queue_events.csv"))
    prefetch_warmup_rows = list(read("prefetch_warmup_events.csv"))
    prefetch_rows = list(read("prefetch_events.csv"))
    link_warmup_rows = list(read("link_warmup_events.csv"))
    link_rows = list(read("link_events.csv"))

    warmup_state, required, warmup_counts = _validate_warmup(
        warmup_rows, backend, first_active, periods
    )
    demands, responses, lifecycle_keys = _validate_request_lifecycle(
        demand_rows, response_rows, consumer_rows, backend
    )
    _merge_clock_keys(required, lifecycle_keys)
    bursts, burst_keys = _validate_bursts(burst_rows, demands, backend)
    _merge_clock_keys(required, burst_keys)
    mapping_policies, mapping_observations = _classify_mapping_policy(
        bursts, demands, backend["channels"]
    )
    warmup_queue_domain = (
        "main" if backend["topology"] == "direct" else "memory"
    )
    warmup_queue_clock_phases = {
        _clock_key(row, "domain_cycle"): int(row["run_phase"])
        for row in warmup_rows
        if row["event"] == f"clock_{warmup_queue_domain}"
    }
    (
        _,
        _,
        warmup_queue_count,
        warmup_queue_contention,
        warmup_queue_distinct_priority_contention,
        warmup_queue_policy_id,
        warmup_queue_peak,
    ) = _validate_queue(
        queue_warmup_rows,
        epoch=0,
        topology=backend["topology"],
        bursts=None,
        warmup_clock_phases=warmup_queue_clock_phases,
    )
    (
        queue_keys,
        queue_phases,
        queue_count,
        queue_contention,
        queue_distinct_priority_contention,
        queue_policy_id,
        queue_peak,
    ) = (
        _validate_queue(
            queue_rows,
            epoch=1,
            topology=backend["topology"],
            bursts=bursts,
        )
    )
    if max(warmup_queue_peak, queue_peak) > backend["memory_queue_depth"]:
        raise ValueError("G10 queue occupancy exceeds elaborated depth")
    _merge_clock_keys(required, queue_keys)
    prefetch_warmup_keys, _, warmup_prefetch_counts = _validate_prefetch(
        prefetch_warmup_rows, epoch=0
    )
    prefetch_keys, prefetch_phases, prefetch_counts = _validate_prefetch(
        prefetch_rows, epoch=1
    )
    if {
        int(row["request_id"])
        for row in prefetch_rows
        if row["event"] == "issue"
    } != {
        int(row["request_id"])
        for row in queue_rows
        if row["event"] == "accept" and row["traffic_class"] == 1
    }:
        raise ValueError("G10 prefetch issue/queue identity mismatch")
    # Warmup joins are checked directly against the already reconstructed
    # warmup memory clock rather than merged into measured requirements.
    warmup_memory_clocks = {
        _clock_key(row, "domain_cycle")
        for row in warmup_rows
        if row["event"] == "clock_memory"
    }
    if not prefetch_warmup_keys["memory"].issubset(warmup_memory_clocks):
        raise ValueError("G10 warmup prefetch clock join mismatch")
    _merge_clock_keys(required, prefetch_keys)
    warmup_link_clock_phases = {
        _clock_key(row, "domain_cycle"): int(row["run_phase"])
        for row in warmup_rows
        if row["event"] == "clock_link"
    }
    _, _, warmup_link_counts, warmup_link_config = _validate_link(
        link_warmup_rows,
        epoch=0,
        topology=backend["topology"],
        expected_packets_per_direction=backend["warmup_requests"],
        clock_phases=warmup_link_clock_phases,
    )
    link_keys, link_phases, link_counts, link_config = _validate_link(
        link_rows,
        epoch=1,
        topology=backend["topology"],
        expected_packets_per_direction=backend["measured_requests"],
    )
    if warmup_link_config != link_config:
        raise ValueError("G10 warmup/measured link configuration differs")
    if link_config is not None:
        link_config = {
            **link_config,
            "header_bytes": backend["link_header_bytes"],
            "crc_bytes": backend["link_crc_bytes"],
            "error_rate_ppm": backend["link_error_rate_ppm"],
            "error_seed": backend["link_error_seed"],
        }
    _merge_clock_keys(required, link_keys)
    native_keys, burst_completion = _validate_native_lifecycle(
        mapping_rows, dram_rows, bursts, backend
    )
    _merge_clock_keys(required, native_keys)
    _validate_linked_hit_coverage(
        demands,
        responses,
        bursts,
        burst_completion,
        backend["topology"],
    )
    occupancy_keys, occupancy_phases, occupancy_count = _validate_occupancy(
        read("occupancy_events.csv")
    )
    _merge_clock_keys(required, occupancy_keys)
    for domain in DOMAINS:
        for key, phase in prefetch_phases[domain].items():
            if (
                key in occupancy_phases[domain]
                and occupancy_phases[domain][key] != phase
            ):
                raise ValueError("G10 prefetch/occupancy phase mismatch")
            occupancy_phases[domain][key] = phase
        for key, phase in queue_phases[domain].items():
            if (
                key in occupancy_phases[domain]
                and occupancy_phases[domain][key] != phase
            ):
                raise ValueError("G10 queue/occupancy phase mismatch")
            occupancy_phases[domain][key] = phase
        for key, phase in link_phases[domain].items():
            if (
                key in occupancy_phases[domain]
                and occupancy_phases[domain][key] != phase
            ):
                raise ValueError("G10 link/occupancy phase mismatch")
            occupancy_phases[domain][key] = phase
    clock_counts, final_clock_state = _validate_clocks(
        read("clock_events.csv"),
        warmup_state,
        required,
        occupancy_phases,
        periods,
    )
    _validate_clock_aggregates(
        backend, baselines, warmup_state, final_clock_state
    )
    if (
        warmup_counts["request_accept"] != backend["warmup_requests"]
        or warmup_counts["dram_schedule"]
        != backend["scheduler_warmup_transactions"]
    ):
        raise ValueError("G10 warmup summary differs from raw evidence")
    g07_report = (
        validate_g07_evidence(project_root, evidence_root)
        if (evidence_root / "g07").exists()
        else None
    )
    channel_transactions = [
        sum(int(row["channel"]) == channel for row in mapping_rows)
        for channel in range(backend["channels"])
    ]
    channel_schedules = [
        sum(
            row["event"] == "schedule"
            and int(row["channel"]) == channel
            for row in dram_rows
        )
        for channel in range(backend["channels"])
    ]
    if channel_transactions != channel_schedules:
        raise ValueError("G10 per-channel lifecycle counts differ")
    return {
        "schema_version": "varp.g10.raw-evidence-validation.v1",
        "execution_case_id": backend["execution_case_id"],
        "original_case_id": backend["original_case_id"],
        "resolved_execution_config_sha256": backend[
            "resolved_execution_config_sha256"
        ],
        "backend_elaboration_key_sha256": backend[
            "backend_elaboration_key_sha256"
        ],
        "backend_runtime_key_sha256": backend[
            "backend_runtime_key_sha256"
        ],
        "repetition": backend["repetition"],
        "topology": backend["topology"],
        "channels": backend["channels"],
        "consumer_numerator": backend["consumer_numerator"],
        "consumer_denominator": backend["consumer_denominator"],
        "consumer_fifo_depth": backend["consumer_fifo_depth"],
        "reorder_depth": backend["reorder_depth"],
        "mapping_policy_id": backend["mapping_policy_id"],
        "prefetch_policy_id": backend["prefetch_policy_id"],
        "prefetch_distance_tiles": backend["prefetch_distance_tiles"],
        "double_buffer_depth": backend["double_buffer_depth"],
        "main_period_fs": backend["main_period_fs"],
        "main_phase_fs": backend["main_phase_fs"],
        "link_period_fs": backend["link_period_fs"],
        "link_phase_fs": backend["link_phase_fs"],
        "memory_period_fs": backend["memory_period_fs"],
        "memory_phase_fs": backend["memory_phase_fs"],
        "dram_phase_fs": backend["dram_phase_fs"],
        "measured_consumer_events": len(consumer_rows),
        "measured_channel_transactions": channel_transactions,
        "measured_channel_schedules": channel_schedules,
        "profile_rate_mtps": backend["profile_rate_mtps"],
        "config_sha256": backend["config_sha256"],
        "normalized_profile_sha256": backend[
            "normalized_profile_sha256"
        ],
        "dram_period_fs": backend["dram_period_fs"],
        "link_period_fs": backend["link_period_fs"],
        "measured_link_configuration": link_config,
        "measured_requests": len(demand_rows),
        "measured_bursts": len(burst_rows),
        "measured_native_transactions": len(mapping_rows),
        "measured_dram_events": len(dram_rows),
        "measured_bank_conflicts": backend["measured_bank_conflicts"],
        "measured_mapping_matching_policies": list(mapping_policies),
        "measured_mapping_observations": mapping_observations,
        "occupancy_samples": occupancy_count,
        "warmup_queue_events": warmup_queue_count,
        "measured_queue_events": queue_count,
        "warmup_queue_policy_id": warmup_queue_policy_id,
        "measured_queue_policy_id": queue_policy_id,
        "memory_queue_depth": backend["memory_queue_depth"],
        "warmup_queue_peak_occupancy": warmup_queue_peak,
        "measured_queue_peak_occupancy": queue_peak,
        "warmup_queue_contention_selections": warmup_queue_contention,
        "measured_queue_contention_selections": queue_contention,
        "warmup_queue_distinct_priority_contention_selections": (
            warmup_queue_distinct_priority_contention
        ),
        "measured_queue_distinct_priority_contention_selections": (
            queue_distinct_priority_contention
        ),
        "warmup_prefetch_event_counts": warmup_prefetch_counts,
        "measured_prefetch_event_counts": prefetch_counts,
        "warmup_link_event_counts": warmup_link_counts,
        "measured_link_event_counts": link_counts,
        "measured_clock_edges": clock_counts,
        "warmup_event_counts": warmup_counts,
        "metric_counters": {
            name: backend[name]
            for name in (
                "measurement_start_fs",
                "measurement_end_fs",
                "warmup_boundary_dram_cycle",
                "final_dram_cycle",
                "measurement_main_cycles",
                "measurement_link_cycles",
                "measurement_memory_fpga_cycles",
                "rtl_requests_accepted",
                "rtl_requests_issued",
                "rtl_internal_bursts_issued",
                "rtl_requests_completed",
                "rtl_delivered_payload_bytes",
                "rtl_consumed_payload_bytes",
                "consumer_active_main_cycles",
                "rtl_npu_starvation_main_cycles",
                "rtl_link_wait_main_cycles",
                "rtl_main_reorder_wait_main_cycles",
                "rtl_memory_ingress_reorder_wait_cycles",
                "rtl_wire_bytes",
                "rtl_link_busy_beats",
                "rtl_link_credit_stall_cycles",
                "rtl_link_rx_fifo_stall_cycles",
                "rtl_memory_command_wait_cycles",
                "rtl_memory_queue_occupancy_area",
                "dram_channel_busy_cycles",
                "dram_channel_row_hits",
                "dram_channel_row_misses",
            )
        },
        "g07_replay": g07_report,
        "valid": True,
    }


def validate_raw_evidence_for_case(
    project_root: Path,
    evidence_root: Path,
    execution_case: dict[str, Any],
) -> dict[str, Any]:
    """Bind a semantically valid raw tree to one exact successor child."""

    from varp.g10_execution import CASE_KEYS, runtime_key_sha256
    from varp.g10_variant import elaboration_key_sha256

    if (
        set(execution_case) != CASE_KEYS
        or hashlib.sha256(
            canonical_json(execution_case["resolved_execution_config"])
        ).hexdigest()
        != execution_case["resolved_execution_config_sha256"]
        or elaboration_key_sha256(
            execution_case["backend_elaboration_key"]
        )
        != execution_case["backend_elaboration_key_sha256"]
        or runtime_key_sha256(execution_case["backend_runtime_key"])
        != execution_case["backend_runtime_key_sha256"]
    ):
        raise ValueError("G10 raw evidence execution case mismatch")
    report = validate_raw_evidence(project_root, evidence_root)
    config = execution_case["resolved_execution_config"]
    experiment = config["experiment"]
    elaboration = execution_case["backend_elaboration_key"]
    runtime = execution_case["backend_runtime_key"]
    expected_identity = {
        "execution_case_id": execution_case["execution_case_id"],
        "original_case_id": execution_case["original_case_id"],
        "resolved_execution_config_sha256": execution_case[
            "resolved_execution_config_sha256"
        ],
        "backend_elaboration_key_sha256": execution_case[
            "backend_elaboration_key_sha256"
        ],
        "backend_runtime_key_sha256": execution_case[
            "backend_runtime_key_sha256"
        ],
        "repetition": config["original"]["repetition"],
    }
    if any(report[name] != value for name, value in expected_identity.items()):
        raise ValueError("G10 raw evidence successor identity mismatch")
    mapping_ids = {
        "linear": 0,
        "burst_interleaved": 1,
        "output_partition": 2,
        "lane_affine": 3,
        "bank_aware": 4,
    }
    prefetch_ids = {
        "none": 0,
        "sequential_next_tile": 1,
        "fixed_distance": 2,
        "adaptive_threshold": 3,
    }
    prefetch = experiment["policies"]["prefetch"]
    expected_distance = (
        prefetch["params"]["distance_tiles"]
        if prefetch["name"] == "fixed_distance"
        else 1 if prefetch["name"] != "none" else 0
    )
    clocks = experiment["clocks"]
    expected = {
        "topology": elaboration["topology"],
        "channels": experiment["memory"]["channels"],
        "consumer_numerator": experiment["consumer"][
            "bytes_per_main_cycle_numerator"
        ],
        "consumer_denominator": experiment["consumer"][
            "bytes_per_main_cycle_denominator"
        ],
        "consumer_fifo_depth": experiment["consumer"]["fifo_depth"],
        "reorder_depth": experiment["links"]["reorder_depth"],
        "mapping_policy_id": mapping_ids[
            experiment["policies"]["mapping"]["name"]
        ],
        "prefetch_policy_id": prefetch_ids[prefetch["name"]],
        "prefetch_distance_tiles": expected_distance,
        "double_buffer_depth": experiment["architecture"][
            "double_buffer_depth"
        ],
        "main_period_fs": clocks["main"]["period_fs"],
        "main_phase_fs": clocks["main"]["phase_fs"],
        "link_period_fs": clocks["link"]["period_fs"],
        "link_phase_fs": clocks["link"]["phase_fs"],
        "memory_period_fs": clocks["memory_fpga"]["period_fs"],
        "memory_phase_fs": clocks["memory_fpga"]["phase_fs"],
        "dram_period_fs": clocks["dram"]["period_fs"],
        "dram_phase_fs": clocks["dram"]["phase_fs"],
        "profile_rate_mtps": experiment["memory"]["data_rate_mtps"],
        "config_sha256": config["dram_profile"]["derived_sha256"],
        "normalized_profile_sha256": config["dram_profile"][
            "source_sha256"
        ],
        "memory_queue_depth": experiment["memory"]["queue_depth"],
    }
    config_mismatches = [
        name
        for name, value in expected.items()
        if report[name] != value
    ]
    if config_mismatches:
        raise ValueError(
            "G10 raw evidence config consumption mismatch: "
            + ",".join(config_mismatches)
        )
    if runtime["original_case_id"] != report["original_case_id"]:
        raise ValueError("G10 raw evidence runtime binding mismatch")
    family = config["original"]["family"]
    level = config["original"]["level"]
    if family == "S":
        factor_proof = validate_s_factor(project_root, report, level)
    elif family == "C":
        factor_proof = validate_c_factor(report, int(level))
    elif family == "R":
        factor_proof = validate_r_factor(
            project_root, report, int(level)
        )
    elif family == "QD":
        factor_proof = validate_qd_factor(report, int(level))
    elif family == "QP":
        factor_proof = validate_qp_factor(report, level)
    elif family == "M":
        factor_proof = validate_mapping_factor(report, level)
    elif family == "P":
        prefetch = experiment["policies"]["prefetch"]
        factor_proof = validate_p_factor(
            report,
            prefetch["name"],
            distance_tiles=prefetch["params"].get("distance_tiles"),
        )
    elif family == "L":
        count, width = level.split("x", 1)
        factor_proof = validate_l_factor(
            report, int(count), int(width)
        )
    elif family == "LL":
        factor_proof = validate_ll_factor(report, int(level))
    elif family == "LF":
        factor_proof = validate_lf_factor(report, int(level))
    elif family == "CR":
        numerator, denominator = level.split("/", 1)
        factor_proof = validate_cr_factor(
            report, int(numerator), int(denominator)
        )
    elif family == "LR":
        factor_proof = validate_lr_factor(report, int(level))
    else:
        raise ValueError("unknown G10 successor factor family")
    route_proof = derive_route_proof(evidence_root, execution_case)
    return {
        **report,
        "factor_proof": factor_proof,
        "route_proof": route_proof,
    }
