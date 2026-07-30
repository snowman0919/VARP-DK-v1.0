#!/usr/bin/env python3
"""Generate the closed exact-arithmetic G10 tidy metric-row schema."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "schemas/g10/metric_registry.json"
OUTPUT = ROOT / "schemas/g10/metric_row.schema.json"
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


def _nullable(kind: str, **constraints):
    return {"anyOf": [{"type": kind, **constraints}, {"type": "null"}]}


def generated_bytes() -> bytes:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    definitions = {
        **registry["inherited"]["definitions"],
        **registry["additions"]["definitions"],
    }
    metric_conditions = []
    for name in sorted(definitions):
        definition = definitions[name]
        numeric_kind = "ratio" if name in RATIO_METRICS else "integer"
        allowed_kinds = [numeric_kind]
        if name in NULL_REASONS:
            allowed_kinds.append("null")
        representation = {
            "value_kind": {"enum": allowed_kinds},
        }
        if name in NULL_REASONS:
            representation["reason"] = {
                "enum": [NULL_REASONS[name], None]
            }
        metric_conditions.append(
            {
                "if": {"properties": {"metric_name": {"const": name}}},
                "then": {
                    "properties": {
                        "unit": {"const": definition["unit"]},
                        "evidence_type": {
                            "const": definition["evidence_type"]
                        },
                        **representation,
                    }
                },
            }
        )
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://varp.local/schemas/g10/metric_row.schema.json",
        "title": "VARP G10 exact scientific metric row",
        "type": "object",
        "additionalProperties": False,
        "required": [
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
        ],
        "properties": {
            "schema_version": {"const": "varp.g10.metric-row.v1"},
            "execution_case_id": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
            },
            "original_case_id": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
            },
            "repetition": {"type": "integer", "minimum": 0, "maximum": 4},
            "seed": {"type": "integer", "enum": [7, 19, 43]},
            "metric_name": {"type": "string", "enum": sorted(definitions)},
            "scope": {
                "type": "string",
                "enum": ["run", "channel", "link", "queue", "request"],
            },
            "scope_id": _nullable("integer", minimum=0),
            "traffic_class": {
                "enum": ["demand", "prefetch", None]
            },
            "value_kind": {
                "type": "string",
                "enum": ["integer", "ratio", "null"],
            },
            "integer_value": _nullable("integer", minimum=0),
            "numerator": _nullable("integer", minimum=0),
            "denominator": _nullable("integer", minimum=1),
            "decimal": {
                "anyOf": [
                    {
                        "type": "string",
                        "pattern": "^(0|[1-9][0-9]*)(\\.[0-9]+)?$",
                    },
                    {"type": "null"},
                ]
            },
            "unit": {"type": "string", "minLength": 1},
            "evidence_type": {
                "type": "string",
                "enum": registry["full_child_evidence_types"],
            },
            "valid": {"type": "boolean"},
            "reason": {
                "anyOf": [
                    {"type": "string", "minLength": 1},
                    {"type": "null"},
                ]
            },
        },
        "allOf": [
            {
                "if": {"properties": {"scope": {"const": "run"}}},
                "then": {"properties": {"scope_id": {"type": "null"}}},
                "else": {"properties": {"scope_id": {"type": "integer"}}},
            },
            {
                "if": {
                    "properties": {
                        "metric_name": {"const": "channel_transactions"}
                    }
                },
                "then": {
                    "properties": {
                        "scope": {"const": "channel"},
                        "scope_id": {"type": "integer"},
                        "traffic_class": {
                            "enum": ["demand", "prefetch"]
                        },
                    }
                },
                "else": {
                    "properties": {"traffic_class": {"type": "null"}}
                },
            },
            {
                "if": {"properties": {"value_kind": {"const": "integer"}}},
                "then": {
                    "properties": {
                        "integer_value": {"type": "integer", "minimum": 0},
                        "numerator": {"type": "null"},
                        "denominator": {"type": "null"},
                        "decimal": {"type": "null"},
                        "valid": {"const": True},
                        "reason": {"type": "null"},
                    }
                },
            },
            {
                "if": {"properties": {"value_kind": {"const": "ratio"}}},
                "then": {
                    "properties": {
                        "integer_value": {"type": "null"},
                        "numerator": {"type": "integer", "minimum": 0},
                        "denominator": {"type": "integer", "minimum": 1},
                        "decimal": {
                            "type": "string",
                            "pattern": "^(0|[1-9][0-9]*)(\\.[0-9]+)?$",
                        },
                        "valid": {"const": True},
                        "reason": {"type": "null"},
                    }
                },
            },
            {
                "if": {"properties": {"value_kind": {"const": "null"}}},
                "then": {
                    "properties": {
                        "integer_value": {"type": "null"},
                        "numerator": {"type": "null"},
                        "denominator": {"type": "null"},
                        "decimal": {"type": "null"},
                        "valid": {"const": False},
                        "reason": {"type": "string", "minLength": 1},
                    }
                },
            },
            *metric_conditions,
        ],
    }
    return (
        json.dumps(schema, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = generated_bytes()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != expected:
            print(f"G10 metric-row schema is stale: {OUTPUT}", file=sys.stderr)
            return 1
        print(f"G10 metric-row schema is current: {OUTPUT}")
        return 0
    OUTPUT.write_bytes(expected)
    print(f"wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
