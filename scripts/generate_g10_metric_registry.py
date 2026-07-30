#!/usr/bin/env python3
"""Generate the closed G10 registry from the 44 inherited metric definitions."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "schemas/metrics.schema.json"
OUTPUT = ROOT / "schemas/g10/metric_registry.json"
BASE_SHA256 = (
    "09831e4bb0480ac94ae8b4bbd5533d712e1be5479f3086310286dd53cc81f68b"
)
ADDITIONS = {
    "request_latency_p50_main_cycles": {
        "unit": "cycles",
        "source": "nearest-rank p50 of terminal_main_edge - demand_acceptance_main_edge",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "never null for a successful full child",
    },
    "request_latency_p95_main_cycles": {
        "unit": "cycles",
        "source": "nearest-rank p95 of terminal_main_edge - demand_acceptance_main_edge",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "never null for a successful full child",
    },
    "request_latency_max_main_cycles": {
        "unit": "cycles",
        "source": "maximum terminal_main_edge - demand_acceptance_main_edge",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "never null for a successful full child",
    },
    "queue_wait_p50_memory_cycles": {
        "unit": "cycles",
        "source": "nearest-rank p50 of selection_memory_edge - queue_acceptance_memory_edge",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "never null for a successful full child",
    },
    "queue_wait_p95_memory_cycles": {
        "unit": "cycles",
        "source": "nearest-rank p95 of selection_memory_edge - queue_acceptance_memory_edge",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "never null for a successful full child",
    },
    "queue_wait_max_memory_cycles": {
        "unit": "cycles",
        "source": "maximum selection_memory_edge - queue_acceptance_memory_edge",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "never null for a successful full child",
    },
    "bank_conflicts": {
        "unit": "transactions",
        "source": "pinned DRAMsim3 scheduler first_conflict instrumentation",
        "evidence_type": "dram_simulated",
        "scope": "run",
        "null_rule": "null only when instrumentation validation fails, which fails the child",
    },
    "channel_transactions": {
        "unit": "transactions",
        "source": "completed measured 64-byte native DRAM transactions",
        "evidence_type": "dram_simulated",
        "scope": "channel_traffic_class",
        "null_rule": "never null; active zero-count channels are explicit zero rows",
    },
    "max_channel_fraction": {
        "unit": "ratio",
        "source": "max demand channel transactions / total demand channel transactions",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "null on zero demand total, which fails a full child",
    },
    "channel_fraction_range": {
        "unit": "ratio",
        "source": "(max - min) demand channel transactions / total, including active zeros",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "null on zero demand total, which fails a full child",
    },
    "prefetch_queue_pressure": {
        "unit": "ratio",
        "source": "prefetch queue occupancy area / (queue depth * measured memory edges)",
        "evidence_type": "cosim_derived",
        "scope": "run",
        "null_rule": "null with prefetch_inapplicable for A-D or none-prefetch children",
    },
    "prefetch_buffer_peak_tiles": {
        "unit": "tiles",
        "source": "maximum allocated tile slots after each measured memory edge and final drain",
        "evidence_type": "rtl_simulated",
        "scope": "run",
        "null_rule": "null with prefetch_inapplicable for A-D or none-prefetch children",
        "minimum": 0,
        "maximum": 2,
    },
}


def generated_bytes() -> bytes:
    base_bytes = BASE.read_bytes()
    if hashlib.sha256(base_bytes).hexdigest() != BASE_SHA256:
        raise ValueError("inherited metric schema digest changed")
    base = json.loads(base_bytes)
    inherited = base["x-varp-registry"]
    if len(inherited) != 44:
        raise ValueError("G10 requires exactly 44 inherited metrics")
    if set(inherited) & set(ADDITIONS):
        raise ValueError("G10 metric additions overlap inherited names")
    registry = {
        "schema_version": "varp.g10.metric-registry.v1",
        "inherited": {
            "schema_path": "schemas/metrics.schema.json",
            "schema_sha256": BASE_SHA256,
            "count": 44,
            "definitions": inherited,
        },
        "additions": {
            "count": 12,
            "definitions": ADDITIONS,
        },
        "total_count": 56,
        "full_child_evidence_types": [
            "rtl_simulated",
            "dram_simulated",
            "cosim_derived",
        ],
        "quantile_rule": (
            "nearest-rank: sorted[ceil(q*n)-1] for q in {0.50,0.95}"
        ),
        "ratio_rule": (
            "retain nonnegative integer numerator and positive integer "
            "denominator plus canonical decimal; no binary float equality"
        ),
    }
    return (
        json.dumps(
            registry,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = generated_bytes()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != expected:
            print(f"G10 metric registry is stale: {OUTPUT}", file=sys.stderr)
            return 1
        print(f"G10 metric registry is current: {OUTPUT}")
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(expected)
    print(f"wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
