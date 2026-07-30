"""Exact G10 calibration projection and reproduction-space policy."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
from pathlib import Path
from typing import Any

from varp.g10_execution import (
    CASE_KEYS,
    build_runtime_key,
    runtime_key_sha256,
)
from varp.g10_variant import (
    build_elaboration_key,
    elaboration_key_sha256,
)
from varp.plugins.registry import PluginRegistry
from varp.workbench_support import canonical_json


PILOT_REQUESTS = {
    "g10-cal-a-attention-v1": ("attention", 9_216),
    "g10-cal-a-lm-head-v1": ("lm_head", 36_864),
    "g10-cal-a-mlp-v1": ("mlp", 62_208),
    "g10-cal-stress-v1": ("mlp", 62_208),
}
PILOT_KEYS = {
    "pilot_id",
    "elaboration_key_sha256",
    "compile_ns",
    "compile_cache_hit",
    "workload",
    "demand_requests",
    "native_commands",
    "prefetch_commands",
    "runtime_ns",
    "peak_rss_bytes",
    "normalized_evidence_bytes",
    "completed",
}
COMPILE_KEYS = {
    "elaboration_key_sha256",
    "compile_ns",
    "cache_hit",
    "verified",
}
MAX_PILOT_NS = 30 * 60 * 1_000_000_000
MAX_CORE_NS = 200 * 60 * 60 * 1_000_000_000
MAX_BYTES = 250 * 1024**3
MIN_NATIVE_CAPACITY = 65_536
MIN_GUARD_BYTES = 1024**3
PILOT_POLICY_KEYS = {
    "pilot_id",
    "namespace",
    "base_execution_case_id",
    "workload",
    "demand_requests",
    "seed",
    "repetition",
    "warmup_requests",
    "trace_level",
    "scientific_observation",
    "resolved_experiment",
    "dram_profile",
    "elaboration_key",
    "elaboration_key_sha256",
    "pilot_identity_sha256",
}


def _ceil_div(numerator: int, denominator: int) -> int:
    if numerator < 0 or denominator <= 0:
        raise ValueError("invalid G10 calibration ceiling operands")
    return (numerator + denominator - 1) // denominator


def _natural(value: Any, *, positive: bool = False) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= (1 if positive else 0)
    )


def _case(
    execution_cases: list[dict[str, Any]],
    family: str,
    level: str,
    workload: str,
) -> dict[str, Any]:
    matches = [
        row
        for row in execution_cases
        if (
            row["resolved_execution_config"]["original"]["family"],
            row["resolved_execution_config"]["original"]["level"],
            row["resolved_execution_config"]["original"]["workload"],
            row["resolved_execution_config"]["original"]["seed"],
            row["resolved_execution_config"]["original"]["repetition"],
        )
        == (family, level, workload, 7, 0)
    ]
    if len(matches) != 1:
        raise ValueError("G10 calibration source case is ambiguous")
    return matches[0]


def _pilot_record(
    project_root: Path,
    pilot_id: str,
    base: dict[str, Any],
    experiment: dict[str, Any],
    dram_profile: dict[str, Any],
    source_closure_sha256: str,
    registry: PluginRegistry,
) -> dict[str, Any]:
    resolved_config = deepcopy(base["resolved_execution_config"])
    resolved_config["experiment"] = deepcopy(experiment)
    resolved_config["dram_profile"] = deepcopy(dram_profile)
    elaboration = build_elaboration_key(
        project_root,
        resolved_config,
        source_closure_sha256,
        registry=registry,
    )
    workload, requests = PILOT_REQUESTS[pilot_id]
    config_sha256 = hashlib.sha256(canonical_json(resolved_config)).hexdigest()
    runtime = build_runtime_key(
        resolved_config,
        config_sha256,
        elaboration_key_sha256(elaboration),
        source_closure_sha256,
    )
    identity = {
        "domain": "varp.g10.calibration-pilot.v1",
        "pilot_id": pilot_id,
        "base_execution_case_id": base["execution_case_id"],
        "resolved_config_sha256": config_sha256,
        "elaboration_key_sha256": elaboration_key_sha256(elaboration),
        "runtime_key_sha256": runtime_key_sha256(runtime),
    }
    return {
        "pilot_id": pilot_id,
        "namespace": "calibration",
        "base_execution_case_id": base["execution_case_id"],
        "workload": workload,
        "demand_requests": requests,
        "seed": 7,
        "repetition": 0,
        "warmup_requests": 1,
        "trace_level": "full",
        "scientific_observation": False,
        "resolved_experiment": experiment,
        "dram_profile": dram_profile,
        "elaboration_key": elaboration,
        "elaboration_key_sha256": elaboration_key_sha256(elaboration),
        "pilot_identity_sha256": hashlib.sha256(
            canonical_json(identity)
        ).hexdigest(),
    }


def calibration_execution_case(
    pilot: dict[str, Any],
    base_case: dict[str, Any],
) -> dict[str, Any]:
    """Bind one calibration namespace to the native manager case surface."""

    if (
        not isinstance(pilot, dict)
        or set(pilot) != PILOT_POLICY_KEYS
        or set(base_case) != CASE_KEYS
        or pilot["base_execution_case_id"] != base_case["execution_case_id"]
    ):
        raise ValueError("G10 calibration execution binding mismatch")
    config = deepcopy(base_case["resolved_execution_config"])
    config["experiment"] = deepcopy(pilot["resolved_experiment"])
    config["dram_profile"] = deepcopy(pilot["dram_profile"])
    config_sha = hashlib.sha256(canonical_json(config)).hexdigest()
    elaboration = deepcopy(pilot["elaboration_key"])
    elaboration_sha = elaboration_key_sha256(elaboration)
    runtime = build_runtime_key(
        config,
        config_sha,
        elaboration_sha,
        elaboration["source_closure_sha256"],
    )
    runtime_sha = runtime_key_sha256(runtime)
    identity = {
        "domain": "varp.g10.calibration-pilot.v1",
        "pilot_id": pilot["pilot_id"],
        "base_execution_case_id": base_case["execution_case_id"],
        "resolved_config_sha256": config_sha,
        "elaboration_key_sha256": elaboration_sha,
        "runtime_key_sha256": runtime_sha,
    }
    execution_id = hashlib.sha256(canonical_json(identity)).hexdigest()
    if (
        execution_id != pilot["pilot_identity_sha256"]
        or elaboration_sha != pilot["elaboration_key_sha256"]
    ):
        raise ValueError("G10 calibration execution identity mismatch")
    return {
        "original_order_ordinal": base_case["original_order_ordinal"],
        "original_case_id": base_case["original_case_id"],
        "source_kind": base_case["source_kind"],
        "resolved_execution_config_sha256": config_sha,
        "resolved_execution_config": config,
        "backend_elaboration_key_sha256": elaboration_sha,
        "backend_elaboration_key": elaboration,
        "backend_runtime_key_sha256": runtime_sha,
        "backend_runtime_key": runtime,
        "execution_identity": identity,
        "execution_case_id": execution_id,
    }


def _build_calibration_policy(
    project_root: Path,
    execution_cases: list[dict[str, Any]],
    *,
    self_validate: bool,
) -> dict[str, Any]:
    if (
        len(execution_cases) != 990
        or any(set(row) != CASE_KEYS for row in execution_cases)
    ):
        raise ValueError("G10 calibration policy case population mismatch")
    source_closures = {
        row["backend_elaboration_key"]["source_closure_sha256"]
        for row in execution_cases
    }
    if len(source_closures) != 1:
        raise ValueError("G10 calibration source closure is ambiguous")
    source_closure = next(iter(source_closures))
    registry = PluginRegistry.discover(project_root / "plugins")
    pilots = []
    for pilot_id, workload in (
        ("g10-cal-a-attention-v1", "attention"),
        ("g10-cal-a-lm-head-v1", "lm_head"),
        ("g10-cal-a-mlp-v1", "mlp"),
    ):
        base = _case(execution_cases, "S", "A", workload)
        config = base["resolved_execution_config"]
        pilots.append(
            _pilot_record(
                project_root,
                pilot_id,
                base,
                deepcopy(config["experiment"]),
                deepcopy(config["dram_profile"]),
                source_closure,
                registry,
            )
        )

    base = _case(execution_cases, "S", "D", "mlp")
    stress = deepcopy(base["resolved_execution_config"]["experiment"])
    stress["experiment_id"] = "g10_cal_stress_v1"
    stress["architecture"] = deepcopy(
        _case(execution_cases, "S", "E", "mlp")[
            "resolved_execution_config"
        ]["experiment"]["architecture"]
    )
    rate = _case(execution_cases, "R", "800", "attention")[
        "resolved_execution_config"
    ]
    stress["memory"] = deepcopy(rate["experiment"]["memory"])
    stress["clocks"]["dram"] = deepcopy(rate["experiment"]["clocks"]["dram"])
    stress["memory"]["queue_depth"] = _case(
        execution_cases, "QD", "32", "attention"
    )["resolved_execution_config"]["experiment"]["memory"]["queue_depth"]
    stress["policies"]["queue"] = deepcopy(
        _case(execution_cases, "QP", "priority", "attention")[
            "resolved_execution_config"
        ]["experiment"]["policies"]["queue"]
    )
    stress["policies"]["mapping"] = deepcopy(
        _case(execution_cases, "M", "bank_aware", "attention")[
            "resolved_execution_config"
        ]["experiment"]["policies"]["mapping"]
    )
    stress["policies"]["prefetch"] = deepcopy(
        _case(execution_cases, "P", "fixed_distance:8", "attention")[
            "resolved_execution_config"
        ]["experiment"]["policies"]["prefetch"]
    )
    stress["links"] = deepcopy(
        _case(execution_cases, "L", "4x32", "attention")[
            "resolved_execution_config"
        ]["experiment"]["links"]
    )
    stress["links"]["fixed_latency_cycles"] = 8
    stress["links"]["fifo_depth"] = 2
    stress["links"]["credit_depth"] = 2
    stress["consumer"] = deepcopy(
        _case(execution_cases, "CR", "3/2", "attention")[
            "resolved_execution_config"
        ]["experiment"]["consumer"]
    )
    stress["clocks"]["link"] = deepcopy(
        _case(execution_cases, "LR", "20000000", "attention")[
            "resolved_execution_config"
        ]["experiment"]["clocks"]["link"]
    )
    stress["run"]["waveform"] = "none"
    stress["run"]["trace_level"] = "full"
    pilots.append(
        _pilot_record(
            project_root,
            "g10-cal-stress-v1",
            base,
            stress,
            deepcopy(rate["dram_profile"]),
            source_closure,
            registry,
        )
    )
    artifact = {
        "schema_version": "varp.g10.calibration-policy.v1",
        "source_closure_sha256": source_closure,
        "pilots": pilots,
        "limits": {
            "max_pilot_runtime_ns": MAX_PILOT_NS,
            "max_total_core_ns": MAX_CORE_NS,
            "max_total_bytes": MAX_BYTES,
            "minimum_native_request_capacity": MIN_NATIVE_CAPACITY,
            "maximum_elaboration_keys": 66,
            "maximum_parallel_workers": 4,
            "worker_rss_headroom_numerator": 5,
            "worker_rss_headroom_denominator": 4,
            "maximum_subplan_children": 198,
        },
    }
    if self_validate:
        validate_calibration_policy(
            project_root, execution_cases, artifact
        )
    return artifact


def build_calibration_policy(
    project_root: Path,
    execution_cases: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the three accepted A pilots and one crossed stress pilot."""

    return _build_calibration_policy(
        project_root, execution_cases, self_validate=True
    )


def validate_calibration_policy(
    project_root: Path,
    execution_cases: list[dict[str, Any]],
    artifact: dict[str, Any],
) -> None:
    """Rebuild and compare the complete deterministic pilot policy."""

    if (
        not isinstance(artifact, dict)
        or set(artifact)
        != {
            "schema_version",
            "source_closure_sha256",
            "pilots",
            "limits",
        }
        or artifact["schema_version"] != "varp.g10.calibration-policy.v1"
        or not isinstance(artifact["pilots"], list)
        or len(artifact["pilots"]) != 4
        or any(
            not isinstance(row, dict) or set(row) != PILOT_POLICY_KEYS
            for row in artifact["pilots"]
        )
    ):
        raise ValueError("G10 calibration policy header mismatch")
    expected = _build_calibration_policy(
        project_root, execution_cases, self_validate=False
    )
    if artifact != expected:
        raise ValueError("G10 calibration pilot policy mismatch")


def _validate_pilots(pilots: list[dict[str, Any]]) -> None:
    if (
        not isinstance(pilots, list)
        or len(pilots) != len(PILOT_REQUESTS)
        or {row.get("pilot_id") for row in pilots} != set(PILOT_REQUESTS)
    ):
        raise ValueError("G10 calibration pilot inventory mismatch")
    for row in pilots:
        if (
            not isinstance(row, dict)
            or set(row) != PILOT_KEYS
            or row["completed"] is not True
        ):
            raise ValueError("G10 calibration pilot record mismatch")
        workload, requests = PILOT_REQUESTS[row["pilot_id"]]
        if (
            row["workload"] != workload
            or row["demand_requests"] != requests
            or not isinstance(row["elaboration_key_sha256"], str)
            or len(row["elaboration_key_sha256"]) != 64
            or any(
                character not in "0123456789abcdef"
                for character in row["elaboration_key_sha256"]
            )
            or not _natural(row["compile_ns"])
            or not isinstance(row["compile_cache_hit"], bool)
            or (
                row["compile_cache_hit"]
                and row["compile_ns"] != 0
            )
            or (
                not row["compile_cache_hit"]
                and row["compile_ns"] == 0
            )
            or any(
                not _natural(row[name], positive=True)
                for name in (
                    "native_commands",
                    "runtime_ns",
                    "peak_rss_bytes",
                    "normalized_evidence_bytes",
                )
            )
            or not _natural(row["prefetch_commands"])
            or row["native_commands"] < requests
            or (
                row["pilot_id"] == "g10-cal-stress-v1"
                and row["prefetch_commands"] == 0
            )
            or (
                row["pilot_id"] != "g10-cal-stress-v1"
                and row["prefetch_commands"] != 0
            )
        ):
            raise ValueError("G10 calibration pilot semantics mismatch")
    long_pilots = [
        row
        for row in pilots
        if row["demand_requests"] == 62_208
    ]
    if (
        len(long_pilots) != 2
        or any(row["runtime_ns"] > MAX_PILOT_NS for row in long_pilots)
    ):
        raise ValueError("G10 calibration long pilot exceeds 30 minutes")


def _validate_compile_observations(
    execution_cases: list[dict[str, Any]],
    observations: list[dict[str, Any]],
) -> dict[str, int]:
    expected = {
        row["backend_elaboration_key_sha256"] for row in execution_cases
    }
    if (
        not isinstance(observations, list)
        or {row.get("elaboration_key_sha256") for row in observations}
        != expected
        or len(observations) != len(expected)
        or len(expected) > 66
    ):
        raise ValueError("G10 calibration compile inventory mismatch")
    compile_ns = {}
    for row in observations:
        if (
            not isinstance(row, dict)
            or set(row) != COMPILE_KEYS
            or row["verified"] is not True
            or not isinstance(row["cache_hit"], bool)
            or not _natural(row["compile_ns"])
            or (row["cache_hit"] and row["compile_ns"] != 0)
            or (not row["cache_hit"] and row["compile_ns"] == 0)
        ):
            raise ValueError("G10 calibration compile record mismatch")
        compile_ns[row["elaboration_key_sha256"]] = row["compile_ns"]
    return compile_ns


def _build_calibration(
    execution_cases: list[dict[str, Any]],
    pilots: list[dict[str, Any]],
    compile_observations: list[dict[str, Any]],
    *,
    self_validate: bool,
) -> dict[str, Any]:
    if (
        len(execution_cases) != 990
        or any(set(row) != CASE_KEYS for row in execution_cases)
        or any(
            row["resolved_execution_config"]["backend"][
                "max_demand_requests"
            ]
            < MIN_NATIVE_CAPACITY
            for row in execution_cases
        )
    ):
        raise ValueError("G10 calibration execution population mismatch")
    _validate_pilots(pilots)
    compile_ns = _validate_compile_observations(
        execution_cases, compile_observations
    )
    u_runtime = max(
        _ceil_div(row["runtime_ns"], row["demand_requests"])
        for row in pilots
    )
    u_bytes = max(
        _ceil_div(
            row["normalized_evidence_bytes"], row["demand_requests"]
        )
        for row in pilots
    )
    u_rss = max(row["peak_rss_bytes"] for row in pilots)

    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in execution_cases:
        original = row["resolved_execution_config"]["original"]
        key = (
            original["family"],
            original["level"],
            original["workload"],
        )
        grouped.setdefault(key, []).append(row)
    if len(grouped) != 66 or Counter(map(len, grouped.values())) != {15: 66}:
        raise ValueError("G10 calibration cell population mismatch")

    first_cell_for_key: dict[str, tuple[str, str, str]] = {}
    for cell_key in sorted(grouped):
        keys = {
            row["backend_elaboration_key_sha256"]
            for row in grouped[cell_key]
        }
        if len(keys) != 1:
            raise ValueError("G10 cell recompiles by seed or repetition")
        first_cell_for_key.setdefault(next(iter(keys)), cell_key)

    cells = []
    for family, level, workload in sorted(grouped):
        children = grouped[(family, level, workload)]
        demand_requests = PILOT_REQUESTS[
            f"g10-cal-a-{workload.replace('_', '-')}-v1"
            if workload != "mlp"
            else "g10-cal-a-mlp-v1"
        ][1]
        elaboration_key = children[0]["backend_elaboration_key_sha256"]
        allocated_compile_ns = (
            compile_ns[elaboration_key]
            if first_cell_for_key[elaboration_key]
            == (family, level, workload)
            else 0
        )
        cells.append(
            {
                "family": family,
                "level": level,
                "workload": workload,
                "children": 15,
                "demand_requests_per_child": demand_requests,
                "elaboration_key_sha256": elaboration_key,
                "runtime_rate_ns_per_request": u_runtime,
                "bytes_rate_per_request": u_bytes,
                "cell_runtime_ns": 15 * u_runtime * demand_requests,
                "cell_bytes": 15 * u_bytes * demand_requests,
                "compile_ns": allocated_compile_ns,
            }
        )
    total_core_ns = sum(
        row["cell_runtime_ns"] + row["compile_ns"] for row in cells
    )
    total_bytes = sum(row["cell_bytes"] for row in cells)
    if total_core_ns > MAX_CORE_NS:
        raise ValueError("G10 calibration exceeds 200 core-hours")
    if total_bytes > MAX_BYTES:
        raise ValueError("G10 calibration exceeds 250 GiB")
    artifact = {
        "schema_version": "varp.g10.calibration.v1",
        "pilots": deepcopy(sorted(pilots, key=lambda row: row["pilot_id"])),
        "compile_observations": deepcopy(
            sorted(
                compile_observations,
                key=lambda row: row["elaboration_key_sha256"],
            )
        ),
        "rates": {
            "runtime_ns_per_request": u_runtime,
            "normalized_bytes_per_request": u_bytes,
            "peak_rss_bytes": u_rss,
        },
        "cells": cells,
        "unique_elaboration_keys": len(compile_ns),
        "total_core_ns": total_core_ns,
        "total_bytes": total_bytes,
        "valid": True,
    }
    if self_validate:
        validate_calibration(execution_cases, artifact)
    return artifact


def build_calibration(
    execution_cases: list[dict[str, Any]],
    pilots: list[dict[str, Any]],
    compile_observations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Project all 66 cells from exact integer pilot ceilings."""

    return _build_calibration(
        execution_cases,
        pilots,
        compile_observations,
        self_validate=True,
    )


def validate_calibration(
    execution_cases: list[dict[str, Any]],
    artifact: dict[str, Any],
) -> None:
    """Recompute a calibration artifact without trusting its projections."""

    if (
        not isinstance(artifact, dict)
        or set(artifact)
        != {
            "schema_version",
            "pilots",
            "compile_observations",
            "rates",
            "cells",
            "unique_elaboration_keys",
            "total_core_ns",
            "total_bytes",
            "valid",
        }
        or artifact["schema_version"] != "varp.g10.calibration.v1"
        or artifact["valid"] is not True
    ):
        raise ValueError("G10 calibration artifact header mismatch")
    rebuilt = _build_calibration(
        execution_cases,
        artifact["pilots"],
        artifact["compile_observations"],
        self_validate=False,
    )
    if artifact != rebuilt:
        raise ValueError("G10 calibration projection mismatch")


def select_reproduction_space(
    calibration: dict[str, Any],
    *,
    free_bytes: int,
    worktree_build_bytes: int,
    physical_cores: int,
    available_memory_bytes: int,
) -> dict[str, Any]:
    """Choose retained, streaming, or blocked from exact capacity facts."""

    for value in (
        free_bytes,
        worktree_build_bytes,
        physical_cores,
        available_memory_bytes,
    ):
        if not _natural(value, positive=True):
            raise ValueError("invalid G10 capacity input")
    if calibration.get("valid") is not True:
        raise ValueError("invalid G10 calibration for capacity selection")
    production = calibration["total_bytes"]
    child_peak = max(row["cell_bytes"] // 15 for row in calibration["cells"])
    guard = max(_ceil_div(production, 10), MIN_GUARD_BYTES)
    retained_required = (
        2 * production + child_peak + worktree_build_bytes + guard
    )
    streaming_required = (
        production + child_peak + worktree_build_bytes + guard
    )
    if free_bytes >= retained_required:
        mode = "retained"
    elif free_bytes >= streaming_required:
        mode = "streaming"
    else:
        mode = "blocked"
    per_worker = _ceil_div(
        5 * calibration["rates"]["peak_rss_bytes"], 4
    )
    workers = min(
        4,
        physical_cores // 2,
        available_memory_bytes // per_worker,
    )
    if workers < 1:
        mode = "blocked"
    return {
        "schema_version": "varp.g10.reproduction-space.v1",
        "mode": mode,
        "free_bytes": free_bytes,
        "production_bytes": production,
        "max_child_bytes": child_peak,
        "worktree_build_bytes": worktree_build_bytes,
        "guard_bytes": guard,
        "retained_required_bytes": retained_required,
        "streaming_required_bytes": streaming_required,
        "per_worker_memory_bytes": per_worker,
        "parallel_workers": workers,
        "pause_floor_bytes": child_peak + worktree_build_bytes + guard,
        "valid": mode != "blocked",
    }
