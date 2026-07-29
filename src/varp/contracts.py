"""Runtime validation for the canonical G02 cross-language contract."""

from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re
from typing import Any

from varp.generated_contract import (
    CONTRACT_SHA256,
    SCHEMA_VERSION,
    Request,
    Response,
)


ROOT = Path(__file__).resolve().parents[2]
SCHEMA_ROOT = ROOT / "schemas"


class ContractError(ValueError):
    """A value violates the locked VARP contract."""


def load_schema(name: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z_]+\.schema\.json", name):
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
            f"({', '.join(expected)}); " + "; ".join(errors)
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
        if schema.get("uniqueItems") and len(
            {
                json.dumps(item, sort_keys=True, separators=(",", ":"))
                for item in value
            }
        ) != len(value):
            raise ContractError(f"{path}: duplicate items are not allowed")
        if "items" in schema:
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
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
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
    schema = load_schema("experiment.schema.json")
    validate_instance(schema, config)
    if config["schema_fingerprint"] != CONTRACT_SHA256:
        raise ContractError("$.schema_fingerprint: generated contract mismatch")
    for name, clock in config["clocks"].items():
        if clock["phase_fs"] >= clock["period_fs"]:
            raise ContractError(f"$.clocks.{name}: phase must be below period")
    link_config = config["links"]
    if link_config["credit_depth"] > link_config["fifo_depth"]:
        raise ContractError(
            "$.links.credit_depth: must not exceed receiver fifo_depth"
        )
    if (
        link_config["crc_bytes"] == 0
        and link_config["error_rate_ppm"] != 0
    ):
        raise ContractError(
            "$.links.error_rate_ppm: must be zero when CRC is disabled"
        )
    if (
        config["run"]["warmup_requests"] + config["run"]["max_requests"]
        > 1 << 32
    ):
        raise ContractError(
            "$.run: warmup_requests plus max_requests must fit u32 ordinals"
        )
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
            and double_buffer == 0
        ),
        "B": (
            channels in {2, 4}
            and links == 0
            and not memory_active
            and not link_active
            and prefetch == "none"
            and double_buffer == 0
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
    rate = config["memory"]["data_rate_mtps"]
    profile = schema["x-varp-dram-profiles"].get(str(rate))
    if profile is None:
        raise ContractError(
            "$.memory.data_rate_mtps: no pinned DRAM profile for this rate"
        )
    observed_profile = {
        "config_path": config["memory"]["config_path"],
        "config_sha256": config["memory"]["config_sha256"],
        "dramsim_commit": config["memory"]["dramsim_commit"],
        "period_fs": config["clocks"]["dram"]["period_fs"],
        "bus_width_bits": config["memory"]["bus_width_bits"],
        "geometry": config["memory"]["geometry"],
    }
    if observed_profile != profile:
        raise ContractError(
            "$.memory: DDR rate/tCK/config/hash/commit/geometry mismatch"
        )
    path = Path(config["memory"]["config_path"])
    if path.is_absolute() or ".." in path.parts:
        raise ContractError("$.memory.config_path: must be repository-relative")


def resolve_experiment_input(config: dict[str, Any]) -> dict[str, Any]:
    """Materialize current defaults into an immutable resolved config copy."""

    resolved = deepcopy(config)
    resolved["contract_version"] = SCHEMA_VERSION
    resolved["schema_fingerprint"] = CONTRACT_SHA256
    links = resolved.get("links")
    if not isinstance(links, dict):
        raise ContractError("$.links: expected object")
    links.setdefault("reorder_depth", 16)
    validate_experiment(resolved)
    return resolved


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
    expected_scope = (
        "channel"
        if name.startswith("channel_")
        else "link"
        if name.startswith("link_")
        else "queue"
        if name.startswith("queue_")
        else "run"
    )
    if row["scope"] != expected_scope:
        raise ContractError("$.scope: does not match metric registry semantics")
    if expected_scope == "run":
        if row["scope_id"] is not None:
            raise ContractError("$.scope_id: run scope requires null")
    elif not _is_integer(row["scope_id"]) or row["scope_id"] < 0:
        raise ContractError("$.scope_id: scoped metric requires nonnegative ID")
    if row["value"] is None:
        if row["valid"] or not row["reason"]:
            raise ContractError(
                "$.value: null requires valid=false and a nonempty reason"
            )
    elif not row["valid"] or row["reason"] is not None:
        raise ContractError(
            "$.valid: numeric values require valid=true and reason=null"
        )
    elif (
        not isinstance(row["value"], (int, float))
        or isinstance(row["value"], bool)
        or not math.isfinite(row["value"])
        or row["value"] < 0
    ):
        raise ContractError("$.value: metric must be a nonnegative finite number")
    if (
        row["value"] is not None
        and row["unit"] == "ratio"
        and not 0 <= row["value"] <= 1
    ):
        raise ContractError("$.value: ratio must be in [0, 1]")


def validate_raw_event(event: dict[str, Any]) -> None:
    validate_instance(load_schema("raw_event.schema.json"), event)
    if (
        event["address_bytes"] is not None
        and event["address_bytes"] % 32 != 0
    ):
        raise ContractError("$.address_bytes: must be 32-byte aligned")
    if (
        event["length_bytes"] is not None
        and event["length_bytes"] % 32 != 0
    ):
        raise ContractError("$.length_bytes: must be a multiple of 32")


def validate_g05_raw_event(event: dict[str, Any]) -> None:
    """Validate the fully expanded, edge-precise G05 RawEventV1 profile."""

    schema = load_schema("raw_event.schema.json")
    validate_raw_event(event)
    missing_columns = sorted(set(schema["properties"]) - set(event))
    if missing_columns:
        raise ContractError(
            "$: G05 event missing columns " + ", ".join(missing_columns)
        )
    required_values = schema["x-varp-g05-event-fields"].get(
        event["event_type"], []
    )
    null_fields = [name for name in required_values if event[name] is None]
    if null_fields:
        raise ContractError(
            "$: G05 event requires non-null " + ", ".join(null_fields)
        )
    if event["event_type"] == "link_tx":
        if event["domain"] != "link" or event["wire_bytes"] <= 0:
            raise ContractError(
                "$: link_tx requires link domain and positive beat bytes"
            )
    if event["event_type"] == "link_rx":
        if (
            event["domain"] != "link"
            or event["wire_bytes"] <= 0
            or event["beat_index"] is not None
        ):
            raise ContractError(
                "$: link_rx requires link domain, positive packet bytes, "
                "and null beat_index"
            )
    if event["event_type"] == "link_stall":
        if (
            event["domain"] != "link"
            or event["credit_available"] != 0
            or not event["reason"]
        ):
            raise ContractError(
                "$: link_stall requires link domain, zero post-edge credit, "
                "and a nonempty reason"
            )
    if event["event_type"] == "fifo_stall":
        if (
            event["domain"] != "link"
            or event["occupancy"] <= 0
            or not event["reason"]
        ):
            raise ContractError(
                "$: fifo_stall requires link domain, positive post-edge "
                "occupancy, and a nonempty reason"
            )
    if event["event_type"] == "failed":
        if (
            event["domain"] != "main"
            or event["direction"] != "response"
            or event["status"] == 0
            or event["error_code"] == 0
            or not event["reason"]
        ):
            raise ContractError(
                "$: failed requires main-domain response terminal status, "
                "error code, and reason"
            )
    if event["error_code"] == 2 and event["status"] != 3:
        raise ContractError(
            "$.error_code: chip-link CRC code requires CRC status"
        )


def validate_g06_raw_event(event: dict[str, Any]) -> None:
    """Validate the fully expanded G06 co-simulation RawEventV1 profile."""

    schema = load_schema("raw_event.schema.json")
    validate_raw_event(event)
    missing_columns = sorted(set(schema["properties"]) - set(event))
    if missing_columns:
        raise ContractError(
            "$: G06 event missing columns " + ", ".join(missing_columns)
        )
    g05_profiles = schema["x-varp-g05-event-fields"]
    g06_profiles = schema["x-varp-g06-event-fields"]
    event_type = event["event_type"]
    if event_type in g05_profiles:
        validate_g05_raw_event(event)
    if event_type not in g05_profiles and event_type not in g06_profiles:
        raise ContractError(
            f"$.event_type: unsupported G06 event {event_type!r}"
        )
    required_values = g06_profiles.get(event_type, [])
    null_fields = [name for name in required_values if event[name] is None]
    if null_fields:
        raise ContractError(
            "$: G06 event requires non-null " + ", ".join(null_fields)
        )

    if event_type == "burst_issued":
        if (
            event["domain"] != "memory_fpga"
            or event["operation"] not in {0, 2}
        ):
            raise ContractError(
                "$: burst_issued requires memory_fpga domain and read/fence"
            )
    elif event_type in {"dram_accepted", "dram_completed"}:
        if (
            event["domain"] != "dram"
            or event["operation"] != 0
            or event["is_write"] is not False
            or event["transaction_bytes"] != 64
            or event["dram_address_bytes"] % 64 != 0
            or event["native_transaction_index"]
            >= event["native_transaction_count"]
        ):
            raise ContractError(
                "$: DRAM event requires a bounded 64-byte read transaction"
            )
    elif event_type == "dequeued":
        if (
            event["domain"] != "memory_fpga"
            or event["operation"] not in {0, 2}
            or event["status"] != 0
            or event["error_code"] != 0
            or event["reason"] != "dram_completion"
        ):
            raise ContractError(
                "$: G06 dequeue requires a successful DRAM completion"
            )
    elif event_type in {"timeout", "deadlock"}:
        if event["domain"] != "harness" or not event["reason"]:
            raise ContractError(
                "$: terminal harness failure requires a nonempty reason"
            )


def validate_raw_event_ledger(events: list[dict[str, Any]]) -> None:
    previous_index = -1
    previous_time = -1
    for position, event in enumerate(events):
        validate_raw_event(event)
        if event["event_index"] <= previous_index:
            raise ContractError(
                f"$[{position}].event_index: must strictly increase"
            )
        if event["sim_time_fs"] < previous_time:
            raise ContractError(
                f"$[{position}].sim_time_fs: must not decrease"
            )
        previous_index = event["event_index"]
        previous_time = event["sim_time_fs"]


def validate_plugin_manifest(manifest: dict[str, Any]) -> None:
    validate_instance(load_schema("plugins.schema.json"), manifest)
    parameter_schema = manifest["parameter_schema"]
    if (
        parameter_schema.get("type") != "object"
        or parameter_schema.get("additionalProperties") is not False
    ):
        raise ContractError(
            "$.parameter_schema: must reject unknown parameters"
        )
    validate_instance(parameter_schema, manifest["defaults"], "$.defaults")
    capabilities = set(manifest["capabilities"])
    if not {"python_reference", "golden_trace"} <= capabilities:
        raise ContractError(
            "$.capabilities: Python reference and golden trace are required"
        )
    if not {
        "scala_synthesizable",
        "scala_simulation",
    } & capabilities:
        raise ContractError(
            "$.capabilities: a Scala implementation capability is required"
        )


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


def validate_chip_link_transaction(
    request: Request, response: Response, *, channels: int
) -> None:
    """Apply the additive G05 chip-link response profile."""

    validate_transaction(request, response, channels=channels)
    if response.error_code == 2 and response.status != 3:
        raise ContractError("chip-link CRC error code requires CRC status")
