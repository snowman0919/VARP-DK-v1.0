"""Host-dependent execution and measurement of one locked G10 pilot."""

from __future__ import annotations

import os
from pathlib import Path
import resource
import subprocess
import time
from typing import Any

from varp.g10_calibration import (
    PILOT_POLICY_KEYS,
    calibration_execution_case,
)
from varp.g10_execution import CASE_KEYS, native_runtime_command
from varp.g10_g07_evidence import materialize_g07_evidence
from varp.g10_raw_evidence import validate_raw_evidence
from varp.workbench_support import write_atomic_absent


TIME_EXECUTABLE = Path("/usr/bin/time")


def _tree_bytes(root: Path) -> int:
    return sum(
        path.stat().st_size
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    )


def _run_timed(
    command: tuple[str, ...],
    peak_rss_path: Path,
) -> tuple[int, int, bytes, bytes]:
    if (
        not TIME_EXECUTABLE.is_file()
        or TIME_EXECUTABLE.is_symlink()
        or not os.access(TIME_EXECUTABLE, os.X_OK)
    ):
        raise ValueError("G10 calibration requires regular /usr/bin/time")
    wrapped = (
        str(TIME_EXECUTABLE),
        "--output",
        str(peak_rss_path),
        "--format",
        "%M",
        "--",
        *command,
    )
    start = time.monotonic_ns()
    completed = subprocess.run(
        wrapped,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    runtime_ns = time.monotonic_ns() - start
    try:
        lines = [
            line
            for line in peak_rss_path.read_text(
                encoding="ascii"
            ).splitlines()
            if line
        ]
        peak_kib = int(lines[-1])
    except (OSError, ValueError) as error:
        raise ValueError("G10 calibration peak RSS record is invalid") from error
    if runtime_ns <= 0 or peak_kib <= 0:
        raise ValueError("G10 calibration timing measurement is invalid")
    return (
        completed.returncode,
        runtime_ns,
        completed.stdout,
        completed.stderr,
    )


def run_calibration_pilot(
    project_root: Path,
    pilot: dict[str, Any],
    base_case: dict[str, Any],
    executable: Path,
    derived_config: Path,
    evidence_root: Path,
    dramsim_output_root: Path,
    log_root: Path,
    *,
    compile_ns: int,
    compile_cache_hit: bool,
) -> dict[str, Any]:
    """Execute one pilot from absent roots and return its measured record."""

    if (
        not isinstance(pilot, dict)
        or set(pilot) != PILOT_POLICY_KEYS
        or set(base_case) != CASE_KEYS
        or not isinstance(compile_ns, int)
        or isinstance(compile_ns, bool)
        or compile_ns < 0
        or not isinstance(compile_cache_hit, bool)
        or (compile_cache_hit and compile_ns != 0)
        or (not compile_cache_hit and compile_ns == 0)
        or log_root.exists()
    ):
        raise ValueError("G10 calibration pilot launch binding mismatch")
    log_root.mkdir(parents=True)
    peak_path = log_root / "peak_rss_kib.txt"
    execution_case = calibration_execution_case(pilot, base_case)
    command = native_runtime_command(
        execution_case,
        executable,
        derived_config,
        evidence_root,
        dramsim_output_root,
    )
    pilot_start_ns = time.monotonic_ns()
    returncode, _native_runtime_ns, stdout, stderr = _run_timed(
        command, peak_path
    )
    write_atomic_absent(log_root / "stdout.log", stdout)
    write_atomic_absent(log_root / "stderr.log", stderr)
    if returncode != 0:
        raise RuntimeError(
            f"G10 calibration pilot failed with exit status {returncode}"
        )
    materialize_g07_evidence(project_root, evidence_root)
    report = validate_raw_evidence(project_root, evidence_root)
    runtime_ns = time.monotonic_ns() - pilot_start_ns
    if (
        report["execution_case_id"] != pilot["pilot_identity_sha256"]
        or report["original_case_id"] != base_case["original_case_id"]
        or report["measured_requests"] != pilot["demand_requests"]
        or report.get("g07_replay", {}).get("valid") is not True
    ):
        raise ValueError("G10 calibration pilot evidence binding mismatch")
    try:
        native_peak_rss_bytes = int(
            peak_path.read_text(encoding="ascii").strip()
        ) * 1024
    except (OSError, ValueError) as error:
        raise ValueError("G10 calibration peak RSS record is invalid") from error
    prefetch_commands = int(
        report["measured_prefetch_event_counts"].get("issue", 0)
    )
    record = {
        "pilot_id": pilot["pilot_id"],
        "elaboration_key_sha256": pilot["elaboration_key_sha256"],
        "compile_ns": compile_ns,
        "compile_cache_hit": compile_cache_hit,
        "workload": pilot["workload"],
        "demand_requests": report["measured_requests"],
        "native_commands": report["measured_native_transactions"],
        "prefetch_commands": prefetch_commands,
        "runtime_ns": runtime_ns,
        "peak_rss_bytes": max(
            native_peak_rss_bytes,
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        ),
        "normalized_evidence_bytes": (
            _tree_bytes(evidence_root) + _tree_bytes(dramsim_output_root)
        ),
        "completed": True,
    }
    if (
        record["normalized_evidence_bytes"] <= 0
        or (
            pilot["pilot_id"] == "g10-cal-stress-v1"
            and prefetch_commands == 0
        )
        or (
            pilot["pilot_id"] != "g10-cal-stress-v1"
            and prefetch_commands != 0
        )
    ):
        raise ValueError("G10 calibration pilot measurement mismatch")
    return record
