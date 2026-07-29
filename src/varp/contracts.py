"""Runtime validation for the canonical G02 cross-language contract."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any

from varp.generated_contract import CONTRACT_SHA256, Request, Response


ROOT = Path(__file__).resolve().parents[2]
SCHEMA_ROOT = ROOT / "schemas"


class ContractError(ValueError):
    """A value violates the locked VARP contract."""


def load_schema(name: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z]+\.schema\.json", name):
        raise ContractError(f"invalid schema name: {name}")
    return json.loads((SCHEMA_ROOT / name).read_text(encoding="utf-8"))


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_instance(
    schema: dict[str, Any], value: Any, path: str = "$"
) -> None:
    """Validate the JSON-Schema subset used by the locked VARP schemas."""

    if "const" in schema and value != schema["const"]:
        raise ContractError(f"{path}: expected constant {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        raise ContractError(f"{path}: value {value!r} is not in the enum")

    expected = schema.get("type")
    if isinstance(expected, list):
        errors: list[str] = []
        for option in expected:
            try:
                validate_instance({**schema, "type": option}, value, path)
                return
            except ContractError as error:
                errors.append(str(error))
        raise ContractError(
            f"{path}: value does not match any allowed type "
            f"({', '.join(expected)})"
        )
    if expected == "object":
        if not isinstance(value, dict):
            raise ContractError(f"{path}: expected object")
        properties = schema.get("properties", {})
        missing = [
            name for name in schema.get("required", []) if name not in value
        ]
        if missing:
            raise ContractError(f"{path}: missing fields {', '.join(missing)}")
        if schema.get("additionalProperties") is False:
            unknown = sorted(set(value) - set(properties))
            if unknown:
                raise ContractError(
                    f"{path}: unknown fields {', '.join(unknown)}"
                )
        for name, item in value.items():
            if name in properties:
                validate_instance(properties[name], item, f"{path}.{name}")
    elif expected == "array":
        if not isinstance(value, list):
            raise ContractError(f"{path}: expected array")
        if len(value) < schema.get("minItems", 0):
            raise ContractError(f"{path}: too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ContractError(f"{path}: too many items")
        for index, item in enumerate(value):
            validate_instance(schema["items"], item, f"{path}[{index}]")
    elif expected == "integer":
        if not _is_integer(value):
            raise ContractError(f"{path}: expected integer")
    elif expected == "number":
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
        ):
            raise ContractError(f"{path}: expected finite number")
    elif expected == "boolean":
        if not isinstance(value, bool):
            raise ContractError(f"{path}: expected boolean")
    elif expected == "string":
        if not isinstance(value, str):
            raise ContractError(f"{path}: expected string")
        if "pattern" in schema and re.fullmatch(schema["pattern"], value) is None:
            raise ContractError(f"{path}: string does not match pattern")
    elif expected == "null":
        if value is not None:
            raise ContractError(f"{path}: expected null")
    elif expected is not None:
        raise ContractError(f"{path}: unsupported schema type {expected}")

    if expected in {"integer", "number"}:
        if "minimum" in schema and value < schema["minimum"]:
            raise ContractError(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ContractError(f"{path}: above maximum {schema['maximum']}")
        if "multipleOf" in schema and value % schema["multipleOf"] != 0:
            raise ContractError(
                f"{path}: must be a multiple of {schema['multipleOf']}"
            )


def validate_experiment(config: dict[str, Any]) -> None:
    validate_instance(load_schema("experiment.schema.json"), config)
    if config["schema_fingerprint"] != CONTRACT_SHA256:
        raise ContractError("$.schema_fingerprint: generated contract mismatch")
    for name, clock in config["clocks"].items():
        if clock["phase_fs"] >= clock["period_fs"]:
            raise ContractError(f"$.clocks.{name}: phase must be below period")
    structure = config["architecture"]["structure"]
    channels = config["memory"]["channels"]
    links = config["links"]["count"]
    prefetch = config["policies"]["prefetch"]["name"]
    memory_active = config["clocks"]["memory_fpga"]["active"]
    link_active = config["clocks"]["link"]["active"]
    double_buffer = config["architecture"]["double_buffer_depth"]
    valid_structure = {
        "A": (
            channels == 1
            and links == 0
            and not memory_active
            and not link_active
            and prefetch == "none"
        ),
        "B": (
            channels in {2, 4}
            and links == 0
            and not memory_active
            and not link_active
            and prefetch == "none"
        ),
        "C": (
            channels in {2, 4}
            and links == 1
            and memory_active
            and link_active
            and prefetch == "none"
        ),
        "D": (
            channels in {2, 4}
            and links in {2, 4}
            and memory_active
            and link_active
            and prefetch == "none"
        ),
        "E": (
            channels in {2, 4}
            and links in {2, 4}
            and memory_active
            and link_active
            and prefetch != "none"
            and double_buffer >= 2
        ),
    }[structure]
    if not valid_structure:
        raise ContractError(
            "$.architecture.structure: incompatible channel/link/prefetch clocks"
        )
    expected_tck_fs = {800: 2_500_000, 1066: 1_876_000, 1333: 1_500_000, 1600: 1_250_000}
    rate = config["memory"]["data_rate_mtps"]
    if config["clocks"]["dram"]["period_fs"] != expected_tck_fs[rate]:
        raise ContractError("$.clocks.dram.period_fs: DDR rate/tCK mismatch")
    path = Path(config["memory"]["config_path"])
    if path.is_absolute() or ".." in path.parts:
        raise ContractError("$.memory.config_path: must be repository-relative")


def validate_metric_row(row: dict[str, Any]) -> None:
    schema = load_schema("metrics.schema.json")
    validate_instance(schema, row)
    registry = schema["x-varp-registry"]
    name = row["metric_name"]
    if name not in registry:
        raise ContractError("$.metric_name: not present in metric registry")
    definition = registry[name]
    if row["unit"] != definition["unit"]:
        raise ContractError("$.unit: does not match metric registry")
    if row["evidence_type"] != definition["evidence_type"]:
        raise ContractError("$.evidence_type: does not match metric registry")
    if row["value"] is None:
        if row["valid"] or not row["reason"]:
            raise ContractError(
                "$.value: null requires valid=false and a nonempty reason"
            )
    elif not row["valid"] or row["reason"] is not None:
        raise ContractError(
            "$.valid: numeric values require valid=true and reason=null"
        )
    if (
        row["value"] is not None
        and row["unit"] == "ratio"
        and not 0 <= row["value"] <= 1
    ):
        raise ContractError("$.value: ratio must be in [0, 1]")


def validate_transaction(
    request: Request, response: Response, *, channels: int
) -> None:
    if not request.is_valid():
        raise ContractError("request violates its generated contract")
    if not response.is_valid():
        raise ContractError("response violates its generated contract")
    if request.address_bytes + request.length_bytes > 1 << 64:
        raise ContractError("request address plus length overflows u64")
    if request.burst_index >= request.burst_count:
        raise ContractError("request burst index is outside burst count")
    if (
        response.request_id != request.request_id
        or response.sequence_id != request.sequence_id
        or response.address_bytes != request.address_bytes
        or response.length_bytes != request.length_bytes
    ):
        raise ContractError("response does not echo request identity and shape")
    if not 0 <= response.channel_id < channels:
        raise ContractError("response channel is outside resolved geometry")
    if response.status == 0 and response.error_code != 0:
        raise ContractError("successful response has a nonzero error code")
