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
