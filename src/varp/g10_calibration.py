"""Exact G10 calibration projection and reproduction-space policy."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Any

from varp.g10_execution import CASE_KEYS


PILOT_REQUESTS = {
    "g10-cal-a-attention-v1": ("attention", 9_216),
    "g10-cal-a-lm-head-v1": ("lm_head", 36_864),
    "g10-cal-a-mlp-v1": ("mlp", 62_208),
    "g10-cal-stress-v1": ("mlp", 62_208),
}
PILOT_KEYS = {
    "pilot_id",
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
