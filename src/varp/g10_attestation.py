"""Host-dependent G10 capacity attestation, kept outside deterministic evidence."""

from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import platform
import socket
from typing import Any, Iterable

from varp.g10_calibration import select_reproduction_space


HOST_KEYS = {
    "schema_version",
    "hostname",
    "system",
    "release",
    "machine",
    "physical_cores",
    "available_memory_bytes",
    "page_size_bytes",
}
STATVFS_KEYS = {
    "schema_version",
    "path",
    "block_size_bytes",
    "fragment_size_bytes",
    "blocks",
    "blocks_free",
    "blocks_available",
    "free_bytes",
}
ISOLATION_KEYS = {
    "schema_version",
    "pilot_ids",
    "evidence_roots",
    "dramsim_output_roots",
    "all_roots_distinct",
    "no_root_ancestor_overlap",
    "separate_dramsim_instances",
    "valid",
}


def _positive_integer(value: Any) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
    )


def _physical_cores() -> int:
    pairs: set[tuple[str, str]] = set()
    physical = None
    core = None
    for line in Path("/proc/cpuinfo").read_text(
        encoding="utf-8"
    ).splitlines():
        if not line.strip():
            if physical is not None and core is not None:
                pairs.add((physical, core))
            physical = None
            core = None
        elif line.startswith("physical id"):
            physical = line.split(":", 1)[1].strip()
        elif line.startswith("core id"):
            core = line.split(":", 1)[1].strip()
    if physical is not None and core is not None:
        pairs.add((physical, core))
    return len(pairs) or (os.cpu_count() or 1)


def _available_memory() -> int:
    for line in Path("/proc/meminfo").read_text(
        encoding="ascii"
    ).splitlines():
        if line.startswith("MemAvailable:"):
            fields = line.split()
            if len(fields) == 3 and fields[2] == "kB":
                return int(fields[1]) * 1024
    raise ValueError("G10 attestation cannot read available memory")


def capture_host() -> dict[str, Any]:
    """Capture host facts that are explicitly excluded from byte comparison."""

    return {
        "schema_version": "varp.g10.host-attestation.v1",
        "hostname": socket.gethostname(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "physical_cores": _physical_cores(),
        "available_memory_bytes": _available_memory(),
        "page_size_bytes": os.sysconf("SC_PAGE_SIZE"),
    }


def capture_statvfs(path: Path) -> dict[str, Any]:
    """Capture capacity on the exact filesystem intended for result roots."""

    resolved = path.resolve()
    if not resolved.exists():
        raise ValueError("G10 attestation filesystem path does not exist")
    stats = os.statvfs(resolved)
    return {
        "schema_version": "varp.g10.statvfs-attestation.v1",
        "path": str(resolved),
        "block_size_bytes": stats.f_bsize,
        "fragment_size_bytes": stats.f_frsize,
        "blocks": stats.f_blocks,
        "blocks_free": stats.f_bfree,
        "blocks_available": stats.f_bavail,
        "free_bytes": stats.f_bavail * stats.f_frsize,
    }


def allocated_tree_bytes(roots: Iterable[Path]) -> int:
    """Measure allocated bytes without following symlinks or double counting."""

    seen: set[tuple[int, int]] = set()
    total = 0
    for root in roots:
        if not root.exists() or root.is_symlink():
            raise ValueError("G10 attestation measured root is invalid")
        candidates = [root] if root.is_file() else root.rglob("*")
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if identity not in seen:
                seen.add(identity)
                total += stat.st_blocks * 512
    if total <= 0:
        raise ValueError("G10 attestation measured tree is empty")
    return total


def prove_process_isolation(
    runs: dict[str, tuple[Path, Path]],
) -> dict[str, Any]:
    """Prove pilot evidence and DRAM output roots are pairwise disjoint."""

    if set(runs) != {
        "g10-cal-a-attention-v1",
        "g10-cal-a-lm-head-v1",
        "g10-cal-a-mlp-v1",
        "g10-cal-stress-v1",
    }:
        raise ValueError("G10 isolation pilot inventory mismatch")
    evidence = [runs[name][0].resolve() for name in sorted(runs)]
    dramsim = [runs[name][1].resolve() for name in sorted(runs)]
    all_roots = evidence + dramsim
    distinct = len(set(all_roots)) == len(all_roots)
    no_overlap = all(
        left == right
        or (
            left not in right.parents
            and right not in left.parents
        )
        for index, left in enumerate(all_roots)
        for right in all_roots[index + 1 :]
    )
    completed_instances = all(
        evidence_root.is_dir()
        and not evidence_root.is_symlink()
        and (evidence_root / "backend.json").is_file()
        and output_root.is_dir()
        and not output_root.is_symlink()
        and any(path.is_file() for path in output_root.rglob("*"))
        for evidence_root, output_root in (
            runs[name] for name in sorted(runs)
        )
    )
    valid = distinct and no_overlap and completed_instances
    return {
        "schema_version": "varp.g10.process-isolation.v1",
        "pilot_ids": sorted(runs),
        "evidence_roots": [str(path) for path in evidence],
        "dramsim_output_roots": [str(path) for path in dramsim],
        "all_roots_distinct": distinct,
        "no_root_ancestor_overlap": no_overlap,
        "separate_dramsim_instances": completed_instances,
        "valid": valid,
    }


def build_capacity_attestation(
    calibration: dict[str, Any],
    host: dict[str, Any],
    statvfs: dict[str, Any],
    process_isolation: dict[str, Any],
    *,
    worktree_build_bytes: int,
) -> dict[str, Any]:
    """Bind measured host capacity to the preregistered scheduling formulas."""

    if (
        set(host) != HOST_KEYS
        or host["schema_version"] != "varp.g10.host-attestation.v1"
        or not _positive_integer(host["physical_cores"])
        or not _positive_integer(host["available_memory_bytes"])
        or not _positive_integer(host["page_size_bytes"])
        or set(statvfs) != STATVFS_KEYS
        or statvfs["schema_version"]
        != "varp.g10.statvfs-attestation.v1"
        or statvfs["free_bytes"]
        != statvfs["blocks_available"] * statvfs["fragment_size_bytes"]
        or not _positive_integer(statvfs["free_bytes"])
        or set(process_isolation) != ISOLATION_KEYS
        or process_isolation["schema_version"]
        != "varp.g10.process-isolation.v1"
        or process_isolation["valid"] is not True
        or not _positive_integer(worktree_build_bytes)
    ):
        raise ValueError("G10 capacity attestation input mismatch")
    capacity = select_reproduction_space(
        calibration,
        free_bytes=statvfs["free_bytes"],
        worktree_build_bytes=worktree_build_bytes,
        physical_cores=host["physical_cores"],
        available_memory_bytes=host["available_memory_bytes"],
    )
    return {
        "schema_version": "varp.g10.capacity-attestation.v1",
        "host": deepcopy(host),
        "statvfs": deepcopy(statvfs),
        "process_isolation": deepcopy(process_isolation),
        "worktree_build_bytes": worktree_build_bytes,
        "scheduler_limits": {
            "parallel_workers": capacity["parallel_workers"],
            "maximum_parallel_workers": 4,
            "physical_core_divisor": 2,
            "maximum_subplan_children": 198,
            "production_waveform": "none",
            "factor_probe_per_elaboration": 1,
        },
        "capacity": capacity,
        "review_status": "pending_human_review",
        "production_ready": False,
    }


def validate_capacity_attestation(
    calibration: dict[str, Any],
    artifact: dict[str, Any],
) -> None:
    """Recompute an unreviewed capacity attestation from its captured facts."""

    if (
        not isinstance(artifact, dict)
        or set(artifact)
        != {
            "schema_version",
            "host",
            "statvfs",
            "process_isolation",
            "worktree_build_bytes",
            "scheduler_limits",
            "capacity",
            "review_status",
            "production_ready",
        }
        or artifact["schema_version"]
        != "varp.g10.capacity-attestation.v1"
        or artifact["review_status"] != "pending_human_review"
        or artifact["production_ready"] is not False
    ):
        raise ValueError("G10 capacity attestation header mismatch")
    rebuilt = build_capacity_attestation(
        calibration,
        artifact["host"],
        artifact["statvfs"],
        artifact["process_isolation"],
        worktree_build_bytes=artifact["worktree_build_bytes"],
    )
    if artifact != rebuilt:
        raise ValueError("G10 capacity attestation projection mismatch")
