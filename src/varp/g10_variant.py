"""Closed, content-addressed elaboration identities for G10 RTL variants."""

from __future__ import annotations

import errno
import hashlib
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
from typing import Any, Callable

from varp.contracts import validate_experiment
from varp.plugins.registry import PluginRecord, PluginRegistry
from varp.workbench_support import (
    canonical_json,
    rename_absent,
    sha256_file,
    strict_json_bytes,
    write_atomic,
)


SCHEMA_VERSION = "varp.g10.elaboration-key.v1"
KEYS = {
    "schema_version",
    "source_closure_sha256",
    "structure",
    "topology",
    "channels",
    "geometry",
    "queue",
    "mapping",
    "prefetch",
    "memory_queue_depth",
    "reorder_depth",
    "consumer",
    "link",
    "workload_compile",
}
PLUGIN_KEYS = {
    "kind",
    "name",
    "api_version",
    "implementation_version",
    "params",
    "manifest_path",
    "manifest_sha256",
    "source_closure_sha256",
    "scala_key",
}
GEOMETRY_KEYS = {
    "ranks",
    "banks",
    "dram_rows",
    "dram_columns",
    "rtl_columns",
    "native_columns",
    "burst_bytes",
    "native_transaction_bytes",
    "bus_width_bits",
}
CONSUMER_KEYS = {
    "bytes_per_main_cycle_numerator",
    "bytes_per_main_cycle_denominator",
    "fifo_depth",
}
LINK_KEYS = {
    "applicable",
    "count",
    "width_bits",
    "fixed_latency_cycles",
    "fifo_depth",
    "credit_depth",
    "credit_return_cycles",
    "header_bytes",
    "crc_bytes",
    "error_rate_ppm",
    "error_seed",
}
WORKLOAD_COMPILE_KEYS = {
    "tile_stride_bytes",
    "address_limit",
    "lines_per_full_tile",
    "double_buffer_depth",
    "prefetch_buffer_lines",
}
HEX = re.compile(r"^[0-9a-f]{64}$")
VARIANT_SCHEMA_VERSION = "varp.g10.rtl-variant.v1"
VARIANT_MANIFEST_KEYS = {
    "schema_version",
    "elaboration_key_sha256",
    "elaboration_key",
    "verilog_path",
    "verilog_sha256",
    "compile_log_path",
    "compile_log_sha256",
}


def _plugin_identity(
    project_root: Path,
    record: PluginRecord,
    reference: dict[str, Any],
) -> dict[str, Any]:
    manifest_path = record.manifest_path.relative_to(project_root)
    closure = {
        "manifest_sha256": sha256_file(record.manifest_path),
        "source_digests": record.manifest.get("source_digests", []),
        "scala_key": record.manifest["scala_key"],
    }
    return {
        "kind": record.manifest["kind"],
        "name": record.manifest["name"],
        "api_version": record.manifest["api_version"],
        "implementation_version": record.manifest[
            "implementation_version"
        ],
        "params": reference["params"],
        "manifest_path": manifest_path.as_posix(),
        "manifest_sha256": closure["manifest_sha256"],
        "source_closure_sha256": hashlib.sha256(
            canonical_json(closure)
        ).hexdigest(),
        "scala_key": closure["scala_key"],
    }


def build_elaboration_key(
    project_root: Path,
    resolved_config: dict[str, Any],
    source_closure_sha256: str,
    *,
    registry: PluginRegistry | None = None,
    execution_profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve every compile-time field into one closed canonical key."""

    if not HEX.fullmatch(source_closure_sha256):
        raise ValueError("invalid G10 source-closure digest")
    if (
        resolved_config.get("schema_version")
        == "varp.g10.resolved-execution-config.v1"
    ):
        from varp.g10_execution import validate_resolved_execution_config

        validate_resolved_execution_config(
            project_root,
            resolved_config,
            registry=registry,
            profiles=execution_profiles,
        )
        resolved_config = resolved_config["experiment"]
    else:
        validate_experiment(resolved_config)
    registry = registry or PluginRegistry.discover(project_root / "plugins")
    registry.validate_resolved_config(resolved_config)
    plugins = registry.create_from_resolved_config(resolved_config)
    workload = plugins["workload"]
    policies = resolved_config["policies"]

    identities = {}
    for kind in ("queue", "mapping", "prefetch"):
        reference = policies[kind]
        record = registry.record(
            kind,
            reference["name"],
            reference["api_version"],
            reference["implementation_version"],
        )
        identities[kind] = _plugin_identity(
            project_root, record, reference
        )

    architecture = resolved_config["architecture"]
    memory = resolved_config["memory"]
    geometry = memory["geometry"]
    links = resolved_config["links"]
    topology = "direct" if links["count"] == 0 else "linked"
    applicable = topology == "linked"
    link = {
        "applicable": applicable,
        "count": links["count"] if applicable else None,
        "width_bits": links["width_bits"] if applicable else None,
        "fixed_latency_cycles": (
            links["fixed_latency_cycles"] if applicable else None
        ),
        "fifo_depth": links["fifo_depth"] if applicable else None,
        "credit_depth": links["credit_depth"] if applicable else None,
        "credit_return_cycles": (
            links["credit_return_cycles"] if applicable else None
        ),
        "header_bytes": links["header_bytes"] if applicable else None,
        "crc_bytes": links["crc_bytes"] if applicable else None,
        "error_rate_ppm": links["error_rate_ppm"] if applicable else None,
        "error_seed": links["error_seed"] if applicable else None,
    }
    lines_per_tile = workload.tile_stride_bytes // 128
    double_buffer_depth = architecture["double_buffer_depth"]
    key = {
        "schema_version": SCHEMA_VERSION,
        "source_closure_sha256": source_closure_sha256,
        "structure": architecture["structure"],
        "topology": topology,
        "channels": memory["channels"],
        "geometry": {
            "ranks": geometry["ranks"],
            "banks": geometry["banks"],
            "dram_rows": geometry["rows"],
            "dram_columns": geometry["columns"],
            "rtl_columns": 64,
            "native_columns": 128,
            "burst_bytes": resolved_config["workload"]["request_bytes"],
            "native_transaction_bytes": 64,
            "bus_width_bits": memory["bus_width_bits"],
        },
        "queue": identities["queue"],
        "mapping": identities["mapping"],
        "prefetch": identities["prefetch"],
        "memory_queue_depth": memory["queue_depth"],
        "reorder_depth": links["reorder_depth"],
        "consumer": {
            "bytes_per_main_cycle_numerator": resolved_config["consumer"][
                "bytes_per_main_cycle_numerator"
            ],
            "bytes_per_main_cycle_denominator": resolved_config["consumer"][
                "bytes_per_main_cycle_denominator"
            ],
            "fifo_depth": resolved_config["consumer"]["fifo_depth"],
        },
        "link": link,
        "workload_compile": {
            "tile_stride_bytes": workload.tile_stride_bytes,
            "address_limit": workload.address_limit,
            "lines_per_full_tile": lines_per_tile,
            "double_buffer_depth": double_buffer_depth,
            "prefetch_buffer_lines": (
                lines_per_tile if double_buffer_depth else 0
            ),
        },
    }
    validate_elaboration_key(key)
    return key


def validate_elaboration_key(key: dict[str, Any]) -> None:
    """Fail closed on noncanonical or internally contradictory keys."""

    if set(key) != KEYS or key.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("G10 elaboration key is not closed")
    if not HEX.fullmatch(key.get("source_closure_sha256", "")):
        raise ValueError("invalid G10 elaboration source closure")
    if (
        key["structure"] not in tuple("ABCDE")
        or key["topology"] not in ("direct", "linked")
        or key["channels"] not in (1, 2, 4)
    ):
        raise ValueError("invalid G10 elaboration structure")
    for name in ("queue", "mapping", "prefetch"):
        identity = key[name]
        if (
            not isinstance(identity, dict)
            or set(identity) != PLUGIN_KEYS
            or identity["kind"] != name
            or not HEX.fullmatch(identity["manifest_sha256"])
            or not HEX.fullmatch(identity["source_closure_sha256"])
        ):
            raise ValueError("invalid G10 elaboration plugin identity")
    geometry = key["geometry"]
    if (
        not isinstance(geometry, dict)
        or set(geometry) != GEOMETRY_KEYS
        or geometry["ranks"] != 2
        or geometry["banks"] != 8
        or geometry["dram_rows"] != 65_536
        or geometry["dram_columns"] != 1_024
        or geometry["rtl_columns"] != 64
        or geometry["native_columns"] != 128
        or geometry["burst_bytes"] != 128
        or geometry["native_transaction_bytes"] != 64
        or geometry["bus_width_bits"] != 64
    ):
        raise ValueError("invalid G10 elaboration geometry")
    if (
        key["memory_queue_depth"] not in (4, 8, 16, 32)
        or key["reorder_depth"] != 16
        or set(key["consumer"]) != CONSUMER_KEYS
        or (
            key["consumer"]["bytes_per_main_cycle_numerator"],
            key["consumer"]["bytes_per_main_cycle_denominator"],
        )
        not in ((3, 2), (16, 1), (48, 1))
        or key["consumer"]["fifo_depth"] != 16
    ):
        raise ValueError("invalid G10 elaboration queue or consumer")
    link = key["link"]
    if not isinstance(link, dict) or set(link) != LINK_KEYS:
        raise ValueError("invalid G10 elaboration link object")
    if key["topology"] == "direct":
        if link != {"applicable": False, **{
            name: None for name in LINK_KEYS - {"applicable"}
        }} or (
            key["structure"] == "A"
            and key["channels"] != 1
        ) or (
            key["structure"] == "B"
            and key["channels"] not in (2, 4)
        ) or key["structure"] not in ("A", "B"):
            raise ValueError("invalid direct G10 elaboration link boundary")
    elif (
        link["applicable"] is not True
        or link["count"] not in (1, 2, 4)
        or link["width_bits"] not in (32, 64, 128, 256)
        or link["fixed_latency_cycles"] not in (1, 2, 4, 8)
        or link["fifo_depth"] not in (2, 4, 8, 16)
        or link["credit_depth"] not in (2, 4, 8, 16)
        or link["credit_depth"] > link["fifo_depth"]
        or link["credit_return_cycles"] != 2
        or link["header_bytes"] != 8
        or link["crc_bytes"] != 0
        or link["error_rate_ppm"] != 0
        or link["error_seed"] != 1
        or key["structure"] not in ("C", "D", "E")
        or key["channels"] not in (2, 4)
        or key["structure"] == "C"
        and link["count"] != 1
        or key["structure"] in ("D", "E")
        and link["count"] not in (2, 4)
    ):
        raise ValueError("invalid linked G10 elaboration link boundary")
    workload = key["workload_compile"]
    if (
        not isinstance(workload, dict)
        or set(workload) != WORKLOAD_COMPILE_KEYS
        or workload["tile_stride_bytes"] not in (4_096, 4_608)
        or workload["address_limit"] <= workload["tile_stride_bytes"]
        or workload["lines_per_full_tile"] not in (32, 36)
        or workload["double_buffer_depth"] not in (0, 2)
        or workload["prefetch_buffer_lines"]
        != (
            workload["lines_per_full_tile"]
            if workload["double_buffer_depth"] == 2
            else 0
        )
    ):
        raise ValueError("invalid G10 elaboration workload boundary")
    prefetch_name = key["prefetch"]["name"]
    if (
        key["structure"] == "E"
        and (
            prefetch_name == "none"
            or workload["double_buffer_depth"] != 2
        )
    ) or (
        key["structure"] != "E"
        and (
            prefetch_name != "none"
            or workload["double_buffer_depth"] != 0
        )
    ):
        raise ValueError("invalid G10 elaboration prefetch boundary")


def elaboration_key_sha256(key: dict[str, Any]) -> str:
    validate_elaboration_key(key)
    return hashlib.sha256(canonical_json(key)).hexdigest()


def scala_generator_arguments(
    key: dict[str, Any], target: Path
) -> tuple[str, ...]:
    """Flatten a validated key into the closed Scala generator boundary."""

    validate_elaboration_key(key)
    workload = key["workload_compile"]
    consumer = key["consumer"]
    arguments = [
        "--topology",
        key["topology"],
        "--target",
        str(target),
        "--channels",
        str(key["channels"]),
        "--queue",
        key["queue"]["name"],
        "--mapping",
        key["mapping"]["name"],
        "--memory-queue-depth",
        str(key["memory_queue_depth"]),
        "--tile-stride-bytes",
        str(workload["tile_stride_bytes"]),
        "--address-limit",
        str(workload["address_limit"]),
        "--consumer-numerator",
        str(consumer["bytes_per_main_cycle_numerator"]),
        "--consumer-denominator",
        str(consumer["bytes_per_main_cycle_denominator"]),
        "--reorder-depth",
        str(key["reorder_depth"]),
        "--consumer-fifo-depth",
        str(consumer["fifo_depth"]),
    ]
    if key["topology"] == "linked":
        link = key["link"]
        prefetch = key["prefetch"]
        distance = (
            prefetch["params"]["distance_tiles"]
            if prefetch["name"] == "fixed_distance"
            else 1
        )
        arguments.extend(
            (
                "--prefetch",
                prefetch["name"],
                "--prefetch-distance-tiles",
                str(distance),
                "--link-count",
                str(link["count"]),
                "--link-width-bits",
                str(link["width_bits"]),
                "--fixed-latency-cycles",
                str(link["fixed_latency_cycles"]),
                "--link-fifo-depth",
                str(link["fifo_depth"]),
                "--credit-depth",
                str(link["credit_depth"]),
                "--credit-return-cycles",
                str(link["credit_return_cycles"]),
                "--header-bytes",
                str(link["header_bytes"]),
                "--crc-bytes",
                str(link["crc_bytes"]),
                "--error-rate-ppm",
                str(link["error_rate_ppm"]),
                "--error-seed",
                str(link["error_seed"]),
                "--workload-line-count",
                str(workload["lines_per_full_tile"]),
                "--double-buffer-depth",
                str(workload["double_buffer_depth"]),
            )
        )
    return tuple(arguments)


def _default_generator(
    arguments: tuple[str, ...],
    project_root: Path,
    sbt: str,
) -> str:
    command = "runMain varp.cosim.GenerateG10Variant " + shlex.join(
        arguments
    )
    completed = subprocess.run(
        [sbt, command],
        cwd=project_root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            "G10 RTL variant generation failed:\n" + completed.stdout
        )
    return completed.stdout


def _validate_cached_variant(
    root: Path,
    key: dict[str, Any],
    digest: str,
) -> dict[str, Any]:
    manifest_path = root / "manifest.json"
    if (
        root.is_symlink()
        or not root.is_dir()
        or manifest_path.is_symlink()
        or not manifest_path.is_file()
    ):
        raise ValueError("G10 RTL variant cache is incomplete")
    manifest = strict_json_bytes(manifest_path.read_bytes())
    if (
        not isinstance(manifest, dict)
        or set(manifest) != VARIANT_MANIFEST_KEYS
        or manifest["schema_version"] != VARIANT_SCHEMA_VERSION
        or manifest["elaboration_key_sha256"] != digest
        or manifest["elaboration_key"] != key
        or manifest["verilog_path"] != "rtl/G10CosimTop.v"
        or manifest["compile_log_path"] != "compile.log"
    ):
        raise ValueError("G10 RTL variant manifest mismatch")
    verilog = root / manifest["verilog_path"]
    log = root / manifest["compile_log_path"]
    if (
        verilog.is_symlink()
        or log.is_symlink()
        or not verilog.is_file()
        or not log.is_file()
        or sha256_file(verilog) != manifest["verilog_sha256"]
        or sha256_file(log) != manifest["compile_log_sha256"]
        or b"module G10CosimTop" not in verilog.read_bytes()
    ):
        raise ValueError("G10 RTL variant payload mismatch")
    return manifest


def generate_rtl_variant(
    project_root: Path,
    cache_root: Path,
    key: dict[str, Any],
    *,
    sbt: str = "sbt",
    generator: Callable[[tuple[str, ...], Path], str] | None = None,
) -> tuple[Path, dict[str, Any], bool]:
    """Generate or strictly reuse one content-addressed Verilog variant."""

    validate_elaboration_key(key)
    digest = elaboration_key_sha256(key)
    destination = cache_root / digest
    if destination.exists():
        return (
            destination,
            _validate_cached_variant(destination, key, digest),
            True,
        )
    cache_root.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=f".{digest}.", dir=cache_root)
    )
    target = staging / "rtl"
    arguments = scala_generator_arguments(key, target)
    try:
        output = (
            generator(arguments, project_root)
            if generator is not None
            else _default_generator(arguments, project_root, sbt)
        )
        log = staging / "compile.log"
        write_atomic(log, output.encode("utf-8"))
        verilog = target / "G10CosimTop.v"
        if (
            not verilog.is_file()
            or verilog.is_symlink()
            or b"module G10CosimTop" not in verilog.read_bytes()
        ):
            raise ValueError("G10 generator did not emit the expected top")
        manifest = {
            "schema_version": VARIANT_SCHEMA_VERSION,
            "elaboration_key_sha256": digest,
            "elaboration_key": key,
            "verilog_path": "rtl/G10CosimTop.v",
            "verilog_sha256": sha256_file(verilog),
            "compile_log_path": "compile.log",
            "compile_log_sha256": sha256_file(log),
        }
        write_atomic(staging / "manifest.json", canonical_json(manifest))
        try:
            rename_absent(staging, destination)
        except OSError as error:
            if error.errno != errno.EEXIST:
                raise
            shutil.rmtree(staging)
            return (
                destination,
                _validate_cached_variant(destination, key, digest),
                True,
            )
        return (
            destination,
            _validate_cached_variant(destination, key, digest),
            False,
        )
    except Exception:
        # Keep the absent-target staging directory for diagnosis.
        raise
