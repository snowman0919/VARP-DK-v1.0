"""Strict G10 metric-registry and exact arithmetic helpers."""

from __future__ import annotations

from decimal import Decimal, localcontext
import hashlib
from pathlib import Path
from typing import Any, Iterable

from varp.workbench_support import strict_json_bytes


REGISTRY = Path("schemas/g10/metric_registry.json")
REGISTRY_SHA256 = (
    "298f68e8de2ce0ff0e6b73cdca53d0b1d7be6731910d6c2d13bf357255153057"
)
BASE_SCHEMA = Path("schemas/metrics.schema.json")
BASE_SCHEMA_SHA256 = (
    "09831e4bb0480ac94ae8b4bbd5533d712e1be5479f3086310286dd53cc81f68b"
)
ROW_SCHEMA = Path("schemas/g10/metric_row.schema.json")
ROW_SCHEMA_SHA256 = (
    "1a94907ee3baeaef0ea8f4e2fe6924ab0a9cbea2d954ff6eb1fde000eb9a1734"
)
ROW_KEYS = {
    "schema_version",
    "execution_case_id",
    "original_case_id",
    "repetition",
    "seed",
    "metric_name",
    "scope",
    "scope_id",
    "traffic_class",
    "value_kind",
    "integer_value",
    "numerator",
    "denominator",
    "decimal",
    "unit",
    "evidence_type",
    "valid",
    "reason",
}
ADDITION_NAMES = {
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
}
RATIO_METRICS = {
    "effective_bandwidth_bytes_per_second",
    "npu_starvation_ratio",
    "row_hit_ratio",
    "channel_busy_ratio",
    "link_wire_busy_ratio",
    "payload_efficiency",
    "queue_mean_occupancy",
    "max_channel_fraction",
    "channel_fraction_range",
    "prefetch_queue_pressure",
}
NULL_REASONS = {
    "link_wire_busy_ratio": "link_inapplicable",
    "payload_efficiency": "link_inapplicable",
    "prefetch_queue_pressure": "prefetch_inapplicable",
    "prefetch_buffer_peak_tiles": "prefetch_inapplicable",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_and_validate(root: Path) -> dict[str, Any]:
    path = root / REGISTRY
    if _sha256(path) != REGISTRY_SHA256:
        raise ValueError("G10 metric-registry digest mismatch")
    registry = strict_json_bytes(path.read_bytes())
    if set(registry) != {
        "schema_version",
        "inherited",
        "additions",
        "total_count",
        "full_child_evidence_types",
        "quantile_rule",
        "ratio_rule",
    }:
        raise ValueError("G10 metric-registry keys are not closed")
    if registry["schema_version"] != "varp.g10.metric-registry.v1":
        raise ValueError("unexpected G10 metric-registry schema")
    base_path = root / BASE_SCHEMA
    if _sha256(base_path) != BASE_SCHEMA_SHA256:
        raise ValueError("inherited metric schema digest mismatch")
    base = strict_json_bytes(base_path.read_bytes())
    inherited = registry["inherited"]
    if (
        inherited["schema_path"] != str(BASE_SCHEMA)
        or inherited["schema_sha256"] != BASE_SCHEMA_SHA256
        or inherited["count"] != 44
        or inherited["definitions"] != base["x-varp-registry"]
    ):
        raise ValueError("G10 inherited metric definitions mismatch")
    additions = registry["additions"]
    if (
        additions["count"] != 12
        or set(additions["definitions"]) != ADDITION_NAMES
        or set(inherited["definitions"]) & ADDITION_NAMES
        or registry["total_count"] != 56
    ):
        raise ValueError("G10 metric additions mismatch")
    if registry["full_child_evidence_types"] != [
        "rtl_simulated",
        "dram_simulated",
        "cosim_derived",
    ]:
        raise ValueError("G10 full-child evidence types mismatch")
    return registry


def nearest_rank(values: Iterable[int], numerator: int) -> int:
    """Return the exact p50/p95 nearest-rank statistic."""

    if numerator not in (50, 95):
        raise ValueError("G10 nearest-rank percentile must be 50 or 95")
    ordered = sorted(values)
    if not ordered:
        raise ValueError("G10 nearest-rank population is empty")
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in ordered
    ):
        raise ValueError("G10 metric populations are nonnegative integers")
    rank = (numerator * len(ordered) + 99) // 100
    return ordered[rank - 1]


def canonical_ratio(numerator: int, denominator: int) -> dict[str, Any]:
    """Retain exact integers and a deterministic non-exponent decimal."""

    if (
        isinstance(numerator, bool)
        or not isinstance(numerator, int)
        or isinstance(denominator, bool)
        or not isinstance(denominator, int)
        or numerator < 0
        or denominator <= 0
    ):
        raise ValueError("G10 ratio requires nonnegative/positive integers")
    precision = max(50, len(str(numerator)) + len(str(denominator)) + 20)
    with localcontext() as context:
        context.prec = precision
        decimal = format(Decimal(numerator) / Decimal(denominator), "f")
    return {
        "numerator": numerator,
        "denominator": denominator,
        "decimal": decimal,
    }


def validate_row(root: Path, row: dict[str, Any]) -> None:
    """Validate strict types and exact arithmetic beyond JSON Schema."""

    registry = load_and_validate(root)
    if _sha256(root / ROW_SCHEMA) != ROW_SCHEMA_SHA256:
        raise ValueError("G10 metric-row schema digest mismatch")
    if set(row) != ROW_KEYS:
        raise ValueError("G10 metric row keys are not closed")
    if row["schema_version"] != "varp.g10.metric-row.v1":
        raise ValueError("unexpected G10 metric-row schema")
    for key in ("execution_case_id", "original_case_id"):
        value = row[key]
        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
        ):
            raise ValueError(f"invalid G10 metric-row {key}")
    if (
        isinstance(row["repetition"], bool)
        or not isinstance(row["repetition"], int)
        or row["repetition"] not in range(5)
        or isinstance(row["seed"], bool)
        or not isinstance(row["seed"], int)
        or row["seed"] not in (7, 19, 43)
    ):
        raise ValueError("invalid G10 metric-row repetition or seed")
    definitions = {
        **registry["inherited"]["definitions"],
        **registry["additions"]["definitions"],
    }
    name = row["metric_name"]
    if name not in definitions:
        raise ValueError("unregistered G10 metric")
    definition = definitions[name]
    if (
        row["unit"] != definition["unit"]
        or row["evidence_type"] != definition["evidence_type"]
        or row["evidence_type"]
        not in registry["full_child_evidence_types"]
    ):
        raise ValueError("G10 metric definition mismatch")
    if row["scope"] not in ("run", "channel", "link", "queue", "request"):
        raise ValueError("invalid G10 metric scope")
    if row["scope"] == "run":
        if row["scope_id"] is not None:
            raise ValueError("run-scoped G10 metric has a scope ID")
    elif (
        isinstance(row["scope_id"], bool)
        or not isinstance(row["scope_id"], int)
        or row["scope_id"] < 0
    ):
        raise ValueError("scoped G10 metric lacks an integer scope ID")
    if name == "channel_transactions":
        if (
            row["scope"] != "channel"
            or row["traffic_class"] not in ("demand", "prefetch")
        ):
            raise ValueError("channel transaction dimensions mismatch")
    elif row["traffic_class"] is not None:
        raise ValueError("unexpected G10 metric traffic class")

    kind = row["value_kind"]
    numeric_kind = "ratio" if name in RATIO_METRICS else "integer"
    null_reason = NULL_REASONS.get(name)
    if kind == "null":
        if null_reason is None or row["reason"] != null_reason:
            raise ValueError("G10 metric null representation is not applicable")
    elif kind != numeric_kind:
        raise ValueError(
            f"G10 metric {name} requires {numeric_kind} representation"
        )

    if kind == "integer":
        value = row["integer_value"]
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            or any(
                row[key] is not None
                for key in ("numerator", "denominator", "decimal")
            )
            or row["valid"] is not True
            or row["reason"] is not None
        ):
            raise ValueError("invalid integer G10 metric value")
        if name == "prefetch_buffer_peak_tiles" and value > 2:
            raise ValueError("prefetch buffer peak exceeds two tiles")
    elif kind == "ratio":
        expected = canonical_ratio(row["numerator"], row["denominator"])
        if (
            row["integer_value"] is not None
            or row["decimal"] != expected["decimal"]
            or row["valid"] is not True
            or row["reason"] is not None
        ):
            raise ValueError("invalid ratio G10 metric value")
    elif kind == "null":
        if (
            any(
                row[key] is not None
                for key in (
                    "integer_value",
                    "numerator",
                    "denominator",
                    "decimal",
                )
            )
            or row["valid"] is not False
            or not isinstance(row["reason"], str)
            or not row["reason"]
        ):
            raise ValueError("invalid null G10 metric value")
    else:
        raise ValueError("invalid G10 metric value kind")
