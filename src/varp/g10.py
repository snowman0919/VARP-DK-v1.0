"""G10 experiment-matrix operations evidence and independent validation.

This stage deliberately implements only the matrix/operations gate.  The
current repository has no qualifying end-to-end G10 timing backend, so every
planned child is retained as either invalid_config or unsupported_backend.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
import csv
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterable

from varp.contracts import resolve_experiment_input, validate_experiment
from varp.g08 import (
    _all_regular_files,
    _compare_trees,
    _verify_recursive_checksums,
)
from varp.plugins.registry import PluginRegistry
from varp.workbench import Workbench
from varp.workbench_support import (
    canonical_json,
    fsync_dir,
    project_relative_path,
    rename_absent,
    require_clean_source,
    sha256_bytes,
    sha256_file,
    source_inputs,
    strict_json_bytes,
    write_atomic,
    write_canonical,
)


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_RELATIVE = Path("results/runs/g10-experiment-matrix")
CONTRACT = Path("docs/decisions/G10_experiment_matrix_contract.md")
BASE = Path("configs/experiments/g10_base.json")
CLAIM_AUDIT = Path("docs/claim_audits/G10.md")
STAGE_REPORT = Path("docs/stage_reports/G10.md")
CONTRACT_VERSION = "1.0.0"
CONTRACT_FILE_SHA256 = (
    "446b65a45a4764c0f9a6aaef97658ff644878901f6fd737b758f226775f88264"
)
CONTRACT_GIT_BLOB = "386884b331156d8d87d238d8bb5d84fd6412c402"
TEST_RESUME_CONTEXT_SHA256 = "0" * 64
BASE_FILE_SHA256 = (
    "abcc6ddd89dd47d0c6b0b1dae64794f1581a20ef5d220cf29e379989796a1a47"
)
BASE_GIT_BLOB = "35c32028347f01b119e279af83712da762d9d8ec"
SEEDS = (7, 19, 43)
REPETITIONS = range(5)
PINNED_CONFIG_PLUGIN_REJECTIONS = {
    ("M", "output_partition"),
    ("M", "lane_affine"),
    ("M", "bank_aware"),
    ("P", "fixed_distance:2"),
    ("P", "fixed_distance:4"),
    ("P", "fixed_distance:8"),
    ("P", "adaptive_threshold"),
}
WORKLOADS = {
    "attention": (1024, 1152),
    "lm_head": (1152, 4096),
    "mlp": (1152, 6912),
}
TOP_ENTRIES = {
    "checksums.sha256",
    "claim_audit.md",
    "clean_source_manifest.json",
    "environment.json",
    "hypothesis.md",
    "matrix_manifest.json",
    "cases.csv",
    "attempts.jsonl",
    "aggregate_metrics.csv",
    "component_evidence.json",
    "resume_evidence.json",
    "capability_matrix.svg",
    "report.md",
    "operations_probe",
    "subplans",
    "states",
    "cases",
}
CASE_CSV_FIELDS = (
    "ordinal",
    "case_id",
    "family",
    "level",
    "workload",
    "seed",
    "repetition",
    "disposition",
    "status",
    "error_code",
    "attempted_input_sha256",
    "resolved_config_sha256",
    "attempts",
)
ATTEMPT_FIELDS = (
    "schema_version",
    "case_id",
    "logical_attempt",
    "physical_reservation",
    "status",
    "error_code",
    "payload",
    "previous_digest",
    "digest",
)
AGGREGATE_FIELDS = (
    "family",
    "level",
    "workload",
    "seed",
    "metric_name",
    "evidence_type",
    "n_planned",
    "n_succeeded_full",
    "n_succeeded_component",
    "n_succeeded_modeled",
    "n_invalid",
    "n_unsupported",
    "n_execution_failed",
    "n_canceled",
    "n_skipped",
    "n_attempts",
    "n_operational_failures",
    "n_retries",
    "n_numeric",
    "mean_numerator",
    "mean_denominator",
    "mean_decimal",
    "p50",
    "p95",
    "min",
    "max",
    "range",
    "decision_valid",
)


def _json_digest(value: Any) -> str:
    return sha256_bytes(canonical_json(value))


def _csv_bytes(fields: Iterable[str], rows: Iterable[dict[str, Any]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream, fieldnames=list(fields), lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def _jsonl_bytes(rows: Iterable[dict[str, Any]]) -> bytes:
    return b"".join(canonical_json(row) for row in rows)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        strict_json_bytes(line + b"\n")
        for line in path.read_bytes().splitlines()
    ]


def _write_recursive_checksums(root: Path) -> None:
    """Write in the same Path-component order used by strict verification."""

    lines = [
        f"{sha256_file(root / relative)}  {relative}\n"
        for relative in _all_regular_files(root)
        if relative != "checksums.sha256"
    ]
    write_atomic(root / "checksums.sha256", "".join(lines).encode())


def _artifact_inventory(root: Path) -> list[dict[str, Any]]:
    return [
        {
            "path": relative,
            "byte_count": (root / relative).stat().st_size,
            "sha256": sha256_file(root / relative),
        }
        for relative in _all_regular_files(root)
        if relative not in {"artifact_manifest.json", "checksums.sha256"}
    ]


@contextmanager
def _manager_lock(path: Path):
    """Shared advisory lock used by scientific and probe attempt managers."""

    lock_root = Path(tempfile.gettempdir()) / "varp-g10-manager-locks"
    lock_root.mkdir(parents=True, exist_ok=True)
    stable = lock_root / f"{sha256_bytes(str(path.resolve()).encode())}.lock"
    with stable.open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _manager_reconcile(
    attempts_root: Path,
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> list[dict[str, Any]]:
    """Validate the durable chain and return its records in logical order."""

    attempts_root.mkdir(parents=True, exist_ok=True)
    names = sorted(
        path.name
        for path in attempts_root.iterdir()
        if path.is_dir() and len(path.name) == 8 and path.name.isdigit()
    )
    allowed = set(names) | {
        f".{index:08d}.staging"
        for index in range(len(names) + 1)
        if (attempts_root / f".{index:08d}.staging").is_dir()
    }
    if {path.name for path in attempts_root.iterdir()} != allowed:
        raise ValueError("G10 manager attempt inventory is contradictory")
    if names != [f"{index:08d}" for index in range(len(names))]:
        raise ValueError("G10 manager attempt sequence is not contiguous")
    records: list[dict[str, Any]] = []
    previous = None
    for index, name in enumerate(names):
        record = strict_json_bytes(
            (attempts_root / name / "attempt.json").read_bytes()
        )
        _verify_digest_record(record, f"manager attempt {name}")
        if record.get("resume_context_sha256") != resume_context_sha256:
            raise ValueError("G10 manager attempt resume context mismatch")
        logical = record.get("logical_attempt", record.get("attempt"))
        if logical != index or record["previous_digest"] != previous:
            raise ValueError("G10 manager attempt chain mismatch")
        _verify_recursive_checksums(attempts_root / name)
        records.append(record)
        previous = record["digest"]
    return records


def _manager_marker(
    attempts_root: Path,
) -> tuple[Path | None, dict[str, Any] | None]:
    reservation_root = attempts_root.parent / ".reservations"
    if not reservation_root.exists():
        return None, None
    if not reservation_root.is_dir():
        raise ValueError("G10 manager reservation root is not a directory")
    entries = sorted(reservation_root.iterdir())
    if not entries:
        reservation_root.rmdir()
        return None, None
    if (
        len(entries) != 1
        or not entries[0].is_file()
        or len(entries[0].stem) != 8
        or not entries[0].stem.isdigit()
        or entries[0].suffix != ".json"
    ):
        raise ValueError("G10 manager reservation inventory is contradictory")
    paths = entries
    value = strict_json_bytes(paths[0].read_bytes())
    if (
        paths[0].name != f"{value['logical_attempt']:08d}.json"
        or value["schema_version"] != "varp.g10.reservation.v1"
    ):
        raise ValueError("G10 manager reservation journal mismatch")
    return paths[0], value


def _manager_record_matches_reservation(
    record: dict[str, Any], reservation: dict[str, Any]
) -> bool:
    logical = record.get("logical_attempt", record.get("attempt"))
    return (
        logical == reservation["logical_attempt"]
        and record["physical_reservation"]
        == reservation["physical_reservation"]
        and record["previous_digest"] == reservation["previous_digest"]
        and record["resume_context_sha256"]
        == reservation["resume_context_sha256"]
    )


def _manager_recover(
    attempts_root: Path,
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> tuple[str, Any]:
    marker, reservation = _manager_marker(attempts_root)
    if reservation is not None and reservation.get(
        "resume_context_sha256"
    ) != resume_context_sha256:
        raise ValueError("G10 manager reservation resume context mismatch")
    records = _manager_reconcile(attempts_root, resume_context_sha256)
    stagings = sorted(attempts_root.glob(".*.staging"))
    if reservation is None:
        for staging in stagings:
            shutil.rmtree(staging)
        return "none", None
    logical = reservation["logical_attempt"]
    staging = attempts_root / f".{logical:08d}.staging"
    if logical == len(records):
        expected_previous = records[-1]["digest"] if records else None
        if reservation["previous_digest"] != expected_previous:
            raise ValueError("G10 manager reservation predecessor mismatch")
        if staging.is_dir():
            try:
                _verify_recursive_checksums(staging)
                record = strict_json_bytes(
                    (staging / "attempt.json").read_bytes()
                )
                _verify_digest_record(record, "manager staging attempt")
                if not _manager_record_matches_reservation(
                    record, reservation
                ):
                    raise ValueError("G10 manager staging binding mismatch")
            except (OSError, ValueError):
                shutil.rmtree(staging)
                return "reserved", reservation
            rename_absent(staging, attempts_root / f"{logical:08d}")
            _manager_complete_reservation(attempts_root, logical)
            return "published", record
        if stagings:
            raise ValueError("G10 manager staging ordinal mismatch")
        return "reserved", reservation
    if logical == len(records) - 1:
        record = records[-1]
        if not _manager_record_matches_reservation(record, reservation):
            raise ValueError("G10 manager published reservation mismatch")
        for extra in stagings:
            shutil.rmtree(extra)
        _manager_complete_reservation(attempts_root, logical)
        return "published", record
    raise ValueError("G10 manager reservation does not reconcile")


def _manager_reserve(
    attempts_root: Path,
    *,
    physical: bool,
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> tuple[int, str | None, str | None]:
    recovery, _ = _manager_recover(
        attempts_root, resume_context_sha256
    )
    if recovery == "reserved":
        raise ValueError("G10 manager has an unreconciled reservation")
    records = _manager_reconcile(attempts_root, resume_context_sha256)
    logical = len(records)
    reservation = (
        logical,
        f"{logical:08d}" if physical else None,
        records[-1]["digest"] if records else None,
    )
    reservation_root = attempts_root.parent / ".reservations"
    reservation_root.mkdir()
    write_canonical(
        reservation_root / f"{logical:08d}.json",
        {
            "schema_version": "varp.g10.reservation.v1",
            "logical_attempt": reservation[0],
            "physical_reservation": reservation[1],
            "previous_digest": reservation[2],
            "resume_context_sha256": resume_context_sha256,
        },
    )
    return reservation


def _manager_complete_reservation(
    attempts_root: Path, logical: int
) -> None:
    reservation_root = attempts_root.parent / ".reservations"
    marker = reservation_root / f"{logical:08d}.json"
    if not marker.is_file():
        raise ValueError("G10 manager reservation marker is absent")
    marker.unlink()
    reservation_root.rmdir()


def _manager_publish_directory(
    target: Path, emit: Any, *, checksum: bool = True
) -> None:
    """Build an absent directory, close it, then publish by atomic rename."""

    if target.exists():
        raise ValueError(f"G10 manager target already exists: {target.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.parent / f".{target.name}.staging"
    if staging.exists():
        raise ValueError(f"G10 manager staging exists: {staging.name}")
    staging.mkdir()
    try:
        emit(staging)
        if checksum:
            _write_recursive_checksums(staging)
        rename_absent(staging, target)
    except FileExistsError:
        raise
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


class _ProbeInterrupted(RuntimeError):
    pass


def _terminal_failure_adapter(capture: dict[str, Any]) -> None:
    """Deterministic non-scientific backend used to exercise failure plumbing."""

    capture.update(
        {
            "stdout": b"PROBE_BACKEND_STARTED\n",
            "raw_events": (
                b"event_index,event_type,reason\n"
                b"0,terminal,PROBE_RUNTIME_FAILURE\n"
            ),
            "counters": {
                "schema_version": "varp.g10.partial-counters.v1",
                "raw_events": 1,
                "outstanding": 1,
                "adapter_identity": "probe.v1",
                "request_population": 1,
                "reorder_population": 0,
                "link_fifo_population": {
                    "applicable": False,
                    "reason": "probe backend has no link",
                },
                "link_credit_population": {
                    "applicable": False,
                    "reason": "probe backend has no link",
                },
                "dram_pending_population": {
                    "applicable": False,
                    "reason": "probe backend has no DRAM adapter",
                },
            },
            "queues": {
                "schema_version": "varp.g10.partial-queues.v1",
                "request_queue": 1,
                "memory_queue": {
                    "applicable": False,
                    "reason": "probe backend has no memory queue",
                },
                "reorder_queue": 0,
                "outstanding_queue": 1,
            },
        }
    )
    raise RuntimeError("PROBE_RUNTIME_FAILURE")


def _workload(config: dict[str, Any], name: str) -> None:
    k, n = WORKLOADS[name]
    config["workload"].update({"name": name, "k": k, "n": n})


def _policy(config: dict[str, Any], kind: str, name: str, params=None) -> None:
    config["policies"][kind].update(
        {
            "name": name,
            "api_version": "1.0.0",
            "implementation_version": "1.0.0",
            "params": params or {},
        }
    )


def _structure(config: dict[str, Any], name: str) -> None:
    table = {
        "A": (1, 0, False, "none", 0),
        "B": (4, 0, False, "none", 0),
        "C": (4, 1, True, "none", 0),
        "D": (4, 2, True, "none", 0),
        "E": (4, 2, True, "sequential_next_tile", 2),
    }
    channels, links, active, prefetch, buffer_depth = table[name]
    config["architecture"].update(
        {"structure": name, "double_buffer_depth": buffer_depth}
    )
    config["memory"]["channels"] = channels
    config["links"]["count"] = links
    config["clocks"]["link"]["active"] = active
    config["clocks"]["memory_fpga"]["active"] = active
    _policy(config, "mapping", "linear")
    _policy(config, "prefetch", prefetch)


def _direct_channels(config: dict[str, Any], channels: int) -> None:
    _structure(config, "A" if channels == 1 else "B")
    config["memory"]["channels"] = channels


def logical_cells(base: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the exact ordered 66-cell pre-expansion matrix."""

    cells: list[dict[str, Any]] = []

    def add(
        family: str,
        level: str,
        mutate,
        workloads: Iterable[str] = ("attention",),
        disposition: str = "unsupported_backend",
        error_code: str = "",
        reason: str = "",
    ) -> None:
        for workload in workloads:
            config = deepcopy(base)
            mutate(config)
            _workload(config, workload)
            config["experiment_id"] = (
                f"g10_{family.lower()}_{len(cells):02d}_{workload}"
            )
            cells.append(
                {
                    "cell_ordinal": len(cells),
                    "family": family,
                    "level": level,
                    "workload": workload,
                    "disposition": disposition,
                    "error_code": error_code,
                    "reason": reason,
                    "attempted_input": config,
                }
            )

    for value in "ABCDE":
        add(
            "S",
            value,
            lambda c, value=value: _structure(c, value),
            WORKLOADS,
            reason="no unified A-E timing backend consumes the G10 workload",
        )
    for value in (1, 2, 4):
        add(
            "C",
            str(value),
            lambda c, value=value: _direct_channels(c, value),
            reason="no direct-DDR timing backend consumes the G10 workload",
        )
    for value in (800, 1066, 1333, 1600):
        def rate(c, value=value):
            c["memory"]["data_rate_mtps"] = value
            if value == 1333:
                c["clocks"]["dram"].update(
                    {
                        "period_fs": 1_500_000,
                        "source": "DRAMsim3 DDR3_1Gb_x8_1333.ini tCK",
                    }
                )
                c["memory"].update(
                    {
                        "config_path": "configs/DDR3_1Gb_x8_1333.ini",
                        "config_sha256": (
                            "337e7c051cd90bcf9735c73eb2391530da6be22eb95d"
                            "db593d2be412434de06c"
                        ),
                    }
                )
                c["memory"]["geometry"]["rows"] = 16_384
        invalid = value in {800, 1066}
        add(
            "R",
            str(value),
            rate,
            disposition="invalid_config" if invalid else "unsupported_backend",
            error_code="CONFIG_SCHEMA" if invalid else "",
            reason=(
                "no pinned DRAM profile for this rate"
                if invalid
                else "no qualifying registered-profile G10 timing backend"
            ),
        )
    for value in (4, 8, 16, 32):
        add(
            "QD",
            str(value),
            lambda c, value=value: c["memory"].update(queue_depth=value),
            reason="memory queue depth is not parameterized in a G10 backend",
        )
    for value in ("fifo", "age_aware_fifo", "priority"):
        add(
            "QP",
            value,
            lambda c, value=value: _policy(c, "queue", value),
            reason="queue policy is not parameterized in a G10 timing backend",
        )
    for value in (
        "linear",
        "burst_interleaved",
        "output_partition",
        "lane_affine",
        "bank_aware",
    ):
        invalid = value in {"output_partition", "lane_affine", "bank_aware"}
        add(
            "M",
            value,
            lambda c, value=value: _policy(c, "mapping", value),
            disposition="invalid_config" if invalid else "unsupported_backend",
            error_code="CONFIG_PLUGIN" if invalid else "",
            reason=(
                "required mapping plugin is absent"
                if invalid
                else "mapping is not parameterized in a G10 timing backend"
            ),
        )
    prefetch = [
        ("none", {}),
        ("sequential_next_tile", {}),
        ("fixed_distance", {"distance_tiles": 2}),
        ("fixed_distance", {"distance_tiles": 4}),
        ("fixed_distance", {"distance_tiles": 8}),
        ("adaptive_threshold", {}),
    ]
    for name, params in prefetch:
        level = (
            f"{name}:{params['distance_tiles']}"
            if "distance_tiles" in params
            else name
        )
        invalid = name in {"fixed_distance", "adaptive_threshold"}

        def prefetch_mutate(c, name=name, params=params):
            _structure(c, "D" if name == "none" else "E")
            _policy(c, "prefetch", name, params)

        add(
            "P",
            level,
            prefetch_mutate,
            disposition="invalid_config" if invalid else "unsupported_backend",
            error_code="CONFIG_PLUGIN" if invalid else "",
            reason=(
                "required prefetch plugin is absent"
                if invalid
                else "prefetch is not parameterized in a G10 timing backend"
            ),
        )
    for count in (1, 2, 4):
        for width in (32, 64, 128, 256):
            def link(c, count=count, width=width):
                _structure(c, "C" if count == 1 else "D")
                c["links"].update(count=count, width_bits=width)
            add(
                "L",
                f"{count}x{width}",
                link,
                reason="G05 evidence is capability-only, not a G10 observation",
            )
    for value in (1, 2, 4, 8):
        add(
            "LL",
            str(value),
            lambda c, value=value: c["links"].update(
                fixed_latency_cycles=value
            ),
            reason="G05 evidence is capability-only, not a G10 observation",
        )
    for value in (2, 4, 8):
        def fifo(c, value=value):
            c["links"].update(fifo_depth=value, credit_depth=2)
        add(
            "LF",
            str(value),
            fifo,
            reason="G05 evidence is capability-only, not a G10 observation",
        )
    for numerator, denominator in ((3, 2), (16, 1), (48, 1)):
        def consumer(c, numerator=numerator, denominator=denominator):
            c["consumer"].update(
                bytes_per_main_cycle_numerator=numerator,
                bytes_per_main_cycle_denominator=denominator,
            )
        add(
            "CR",
            f"{numerator}/{denominator}",
            consumer,
            reason="consumer is not parameterized in a G10 timing backend",
        )
    for period in (20_000_000, 14_000_000, 10_000_000, 7_000_000):
        labels = {
            20_000_000: "modeled 50 MHz",
            14_000_000: "modeled 500/7 MHz",
            10_000_000: "modeled 100 MHz",
            7_000_000: "modeled 1000/7 MHz",
        }
        add(
            "LR",
            str(period),
            lambda c, period=period: c["clocks"]["link"].update(
                period_fs=period, source=labels[period]
            ),
            reason="link clock is not parameterized in a G10 timing backend",
        )
    if len(cells) != 66:
        raise ValueError(f"G10 logical cell count mismatch: {len(cells)}")
    return cells


def _contract_sha(root: Path) -> str:
    observed = sha256_file(root / CONTRACT)
    if observed != CONTRACT_FILE_SHA256:
        raise ValueError("G10 contract SHA-256 mismatch")
    blob = subprocess.run(
        ["git", "hash-object", str(CONTRACT)],
        cwd=root,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    if blob != CONTRACT_GIT_BLOB:
        raise ValueError("G10 contract Git blob mismatch")
    return observed


def matrix_spec(root: Path) -> dict[str, Any]:
    base_path = root / BASE
    if sha256_file(base_path) != BASE_FILE_SHA256:
        raise ValueError("G10 base file SHA-256 mismatch")
    blob = subprocess.run(
        ["git", "hash-object", str(BASE)],
        cwd=root,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    if blob != BASE_GIT_BLOB:
        raise ValueError("G10 base Git blob mismatch")
    base = strict_json_bytes(base_path.read_bytes())
    resolved = resolve_experiment_input(base)
    validate_experiment(resolved)
    cells = logical_cells(resolved)
    return {
        "schema_version": "varp.g10.spec.v1",
        "contract_version": CONTRACT_VERSION,
        "contract_sha256": _contract_sha(root),
        "base_path": BASE.as_posix(),
        "base_file_sha256": BASE_FILE_SHA256,
        "base_git_blob": BASE_GIT_BLOB,
        "base_canonical_sha256": _json_digest(base),
        "levels": [
            {"family": row["family"], "level": row["level"]}
            for row in cells
            if row["family"] != "S" or row["workload"] == "attention"
        ],
        "cells": [
            {
                key: row[key]
                for key in (
                    "cell_ordinal",
                    "family",
                    "level",
                    "workload",
                    "disposition",
                    "error_code",
                    "reason",
                )
            }
            for row in cells
        ],
        "seeds": list(SEEDS),
        "repetitions": 5,
        "warmup_requests": 1,
        "hypotheses": _hypotheses(),
        "scientific_execution": "partial",
    }


def _prove_cell_disposition(
    root: Path, cell: dict[str, Any], registry: PluginRegistry
) -> None:
    """Prove that the declared configuration boundary is reproducible."""

    try:
        resolved = resolve_experiment_input(cell["attempted_input"])
        validate_experiment(resolved)
    except (KeyError, TypeError, ValueError):
        if (
            cell["disposition"] == "invalid_config"
            and cell["error_code"] == "CONFIG_SCHEMA"
        ):
            return
        raise ValueError(
            "G10 unexpected schema rejection for "
            f"{cell['family']}/{cell['level']}"
        ) from None
    if (
        cell["disposition"] == "invalid_config"
        and cell["error_code"] == "CONFIG_SCHEMA"
    ):
        raise ValueError(
            "G10 expected schema rejection for "
            f"{cell['family']}/{cell['level']}"
        )
    if (
        cell["disposition"] == "invalid_config"
        and cell["error_code"] == "CONFIG_PLUGIN"
    ):
        identity = (cell["family"], cell["level"])
        if identity not in PINNED_CONFIG_PLUGIN_REJECTIONS:
            raise ValueError(
                "G10 unpinned historical plugin rejection for "
                f"{cell['family']}/{cell['level']}"
            )
        return
    try:
        registry.validate_resolved_config(resolved)
    except (KeyError, TypeError, ValueError):
        if (
            cell["disposition"] == "invalid_config"
            and cell["error_code"] == "CONFIG_PLUGIN"
        ):
            return
        raise ValueError(
            "G10 unexpected plugin rejection for "
            f"{cell['family']}/{cell['level']}"
        ) from None
    if cell["disposition"] == "invalid_config":
        raise ValueError(
            "G10 expected plugin rejection for "
            f"{cell['family']}/{cell['level']}"
        )


def expand_cases(root: Path = ROOT) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    spec = matrix_spec(root)
    spec_sha = _json_digest(spec)
    base = resolve_experiment_input(
        strict_json_bytes((root / BASE).read_bytes())
    )
    cells = logical_cells(base)
    registry = PluginRegistry.discover(root / "plugins")
    for cell in cells:
        _prove_cell_disposition(root, cell, registry)
    cases: list[dict[str, Any]] = []
    for cell in cells:
        for seed in SEEDS:
            for repetition in REPETITIONS:
                attempted = deepcopy(cell["attempted_input"])
                attempted["run"]["seed"] = seed
                attempted["run"]["repetitions"] = 1
                attempted_sha = _json_digest(attempted)
                if cell["disposition"] == "invalid_config":
                    input_kind = "attempted_input"
                    identity_input = attempted
                    resolved = None
                else:
                    resolved = resolve_experiment_input(attempted)
                    validate_experiment(resolved)
                    input_kind = "resolved_config"
                    identity_input = resolved
                identity = {
                    "matrix_spec_sha256": spec_sha,
                    "family": cell["family"],
                    "level": cell["level"],
                    "workload": cell["workload"],
                    "seed": seed,
                    "repetition": repetition,
                    "identity_input_kind": input_kind,
                    "identity_input": identity_input,
                }
                case_id = _json_digest(identity)
                cases.append(
                    {
                        "ordinal": len(cases),
                        "case_id": case_id,
                        "family": cell["family"],
                        "level": cell["level"],
                        "workload": cell["workload"],
                        "seed": seed,
                        "repetition": repetition,
                        "disposition": cell["disposition"],
                        "status": cell["disposition"],
                        "error_code": cell["error_code"],
                        "reason": cell["reason"],
                        "attempted_input": attempted,
                        "attempted_input_sha256": attempted_sha,
                        "resolved_config": resolved,
                        "resolved_config_sha256": (
                            _json_digest(resolved) if resolved else None
                        ),
                    }
                )
    if len(cases) != 990 or len({row["case_id"] for row in cases}) != 990:
        raise ValueError("G10 case expansion mismatch")
    counts = {
        status: sum(row["status"] == status for row in cases)
        for status in ("invalid_config", "unsupported_backend")
    }
    if counts != {"invalid_config": 135, "unsupported_backend": 855}:
        raise ValueError(f"G10 disposition counts mismatch: {counts}")
    return spec, cases


def _resume_context(
    root: Path, commit: str, manifest_sha: str, spec_sha: str
) -> dict[str, Any]:
    registry = PluginRegistry.discover(root / "plugins")
    schema_path = root / "schemas/experiment.schema.json"
    schema = strict_json_bytes(schema_path.read_bytes())
    return {
        "schema_version": "varp.g10.resume-context.v1",
        "producer_commit": commit,
        "matrix_manifest_sha256": manifest_sha,
        "matrix_spec_sha256": spec_sha,
        "contract": {
            "version": CONTRACT_VERSION,
            "sha256": _contract_sha(root),
            "git_blob": CONTRACT_GIT_BLOB,
        },
        "base": {
            "sha256": BASE_FILE_SHA256,
            "git_blob": BASE_GIT_BLOB,
        },
        "profiles": schema["x-varp-dram-profiles"],
        "profile_registry": {
            "path": "schemas/experiment.schema.json",
            "sha256": sha256_file(schema_path),
        },
        "plugins": [list(identity) for identity in registry.identities()],
        "tools": {
            "python": platform.python_version(),
            "manager": "varp.g10.manager.v1",
            "reference_backend": "varp.g08.Workbench",
        },
    }


def _attempt_record(
    case: dict[str, Any],
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> dict[str, Any]:
    record = {
        "schema_version": "varp.g10.attempt.v1",
        "case_id": case["case_id"],
        "logical_attempt": 0,
        "physical_reservation": None,
        "status": case["status"],
        "error_code": case["error_code"] or None,
        "payload": (
            "error.json"
            if case["status"] == "invalid_config"
            else "unsupported.json"
        ),
        "previous_digest": None,
        "resume_context_sha256": resume_context_sha256,
    }
    record["digest"] = _json_digest(record)
    return record


def _verify_digest_record(record: dict[str, Any], label: str) -> None:
    without_digest = dict(record)
    observed = without_digest.pop("digest", None)
    if observed is None or observed != _json_digest(without_digest):
        raise ValueError(f"G10 {label} digest mismatch")


def _probe_attempt_record(
    attempt: int,
    status: str,
    previous_digest: str | None,
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> dict[str, Any]:
    record = {
        "schema_version": "varp.g10.probe-attempt.v1",
        "attempt": attempt,
        "physical_reservation": f"{attempt:08d}",
        "status": status,
        "previous_digest": previous_digest,
        "resume_context_sha256": resume_context_sha256,
    }
    record["digest"] = _json_digest(record)
    return record


def _events(case: dict[str, Any]) -> list[dict[str, Any]]:
    stage = "config" if case["status"] == "invalid_config" else "capability"
    code = case["error_code"] or "UNSUPPORTED_BACKEND"
    return [
        {
            "schema_version": "varp.g10.event.v1",
            "index": 0,
            "case_id": case["case_id"],
            "stage": stage,
            "status": "start",
            "message": f"start {stage}",
        },
        {
            "schema_version": "varp.g10.event.v1",
            "index": 1,
            "case_id": case["case_id"],
            "stage": stage,
            "status": "fail",
            "message": f"fail {stage}: {code}",
        },
    ]


def _write_case(
    root: Path,
    case: dict[str, Any],
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> dict[str, Any]:
    case_root = root / "cases" / case["case_id"]
    (case_root / "attempts").mkdir(parents=True)
    write_canonical(case_root / "input.json", case["attempted_input"])
    write_canonical(
        case_root / "case.json",
        {
            key: case[key]
            for key in (
                "ordinal",
                "case_id",
                "family",
                "level",
                "workload",
                "seed",
                "repetition",
                "disposition",
                "status",
                "error_code",
                "reason",
                "attempted_input_sha256",
                "resolved_config_sha256",
            )
        },
    )
    with _manager_lock(case_root / ".manager.lock"):
        logical, physical, previous = _manager_reserve(
            case_root / "attempts",
            physical=False,
            resume_context_sha256=resume_context_sha256,
        )
        if (logical, physical, previous) != (0, None, None):
            raise ValueError("G10 classification reservation mismatch")
        attempt = _attempt_record(case, resume_context_sha256)

        def emit(attempt_root: Path) -> None:
            write_canonical(attempt_root / "attempt.json", attempt)
            write_atomic(
                attempt_root / "events.jsonl", _jsonl_bytes(_events(case))
            )
            write_atomic(attempt_root / "stdout.log", b"")
            write_atomic(attempt_root / "stderr.log", b"")
            if case["status"] == "invalid_config":
                payload = {
                    "schema_version": "varp.g10.error.v1",
                    "status": "error",
                    "error_code": case["error_code"],
                    "stage": "config",
                    "message": case["reason"],
                    "attempted_input_sha256": case[
                        "attempted_input_sha256"
                    ],
                }
                payload_name = "error.json"
            else:
                payload = {
                    "schema_version": "varp.g10.unsupported.v1",
                    "status": "unsupported_backend",
                    "reason": case["reason"],
                    "resolved_config_sha256": case[
                        "resolved_config_sha256"
                    ],
                    "required_evidence": "succeeded_full",
                }
                payload_name = "unsupported.json"
            write_canonical(attempt_root / payload_name, payload)
            write_canonical(
                attempt_root / "artifact_manifest.json",
                {
                    "schema_version": "varp.g10.artifact.v1",
                    "case_id": case["case_id"],
                    "status": case["status"],
                    "payload": payload_name,
                    "payload_sha256": sha256_file(
                        attempt_root / payload_name
                    ),
                    "inventory": _artifact_inventory(attempt_root),
                },
            )

        _manager_publish_directory(
            case_root / "attempts/00000000", emit
        )
        _manager_complete_reservation(case_root / "attempts", logical)
    return attempt


def _case_csv(cases: list[dict[str, Any]]) -> bytes:
    rows = []
    for case in cases:
        rows.append(
            {
                key: (
                    ""
                    if case.get(key) is None
                    else case.get(key, "")
                )
                for key in CASE_CSV_FIELDS
            }
        )
        rows[-1]["attempts"] = 1
    return _csv_bytes(CASE_CSV_FIELDS, rows)


def _aggregate(cases: list[dict[str, Any]]) -> bytes:
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for case in cases:
        for seed in ("all", str(case["seed"])):
            key = (
                case["family"],
                case["level"],
                case["workload"],
                seed,
            )
            groups.setdefault(key, []).append(case)
    rows: list[dict[str, Any]] = []
    for key, items in groups.items():
        if key[3] == "all" and len(items) != 15:
            raise ValueError("G10 cell aggregation count mismatch")
        if key[3] != "all" and len(items) != 5:
            raise ValueError("G10 seed aggregation count mismatch")
        statuses = {
            status: sum(item["status"] == status for item in items)
            for status in (
                "succeeded_full",
                "succeeded_component",
                "succeeded_modeled",
                "invalid_config",
                "unsupported_backend",
                "execution_failed",
                "canceled",
                "skipped",
            )
        }
        rows.append(
            {
                "family": key[0],
                "level": key[1],
                "workload": key[2],
                "seed": key[3],
                "metric_name": "none",
                "evidence_type": "",
                "n_planned": len(items),
                "n_succeeded_full": statuses["succeeded_full"],
                "n_succeeded_component": statuses["succeeded_component"],
                "n_succeeded_modeled": statuses["succeeded_modeled"],
                "n_invalid": statuses["invalid_config"],
                "n_unsupported": statuses["unsupported_backend"],
                "n_execution_failed": statuses["execution_failed"],
                "n_canceled": statuses["canceled"],
                "n_skipped": statuses["skipped"],
                "n_attempts": len(items),
                "n_operational_failures": 0,
                "n_retries": 0,
                "n_numeric": 0,
                "mean_numerator": "",
                "mean_denominator": "",
                "mean_decimal": "",
                "p50": "",
                "p95": "",
                "min": "",
                "max": "",
                "range": "",
                "decision_valid": "false",
            }
        )
    return _csv_bytes(AGGREGATE_FIELDS, rows)


def _svg(cases: list[dict[str, Any]]) -> bytes:
    invalid = sum(row["status"] == "invalid_config" for row in cases)
    unsupported = len(cases) - invalid
    text = f"""<svg xmlns="http://www.w3.org/2000/svg" width="900" height="280" role="img" aria-labelledby="title desc">
<title id="title">G10 capability matrix status</title>
<desc id="desc">990 planned children: {invalid} invalid configurations and {unsupported} unsupported backends. No scientific execution succeeded.</desc>
<rect width="900" height="280" fill="#fff"/>
<text x="32" y="45" font-family="DejaVu Sans" font-size="24">G10 matrix/operations gate</text>
<rect x="32" y="82" width="{invalid * 800 // 990}" height="54" fill="#d97706"/>
<rect x="{32 + invalid * 800 // 990}" y="82" width="{unsupported * 800 // 990}" height="54" fill="#64748b"/>
<text x="32" y="174" font-family="DejaVu Sans" font-size="18">invalid_config: {invalid}</text>
<text x="32" y="210" font-family="DejaVu Sans" font-size="18">unsupported_backend: {unsupported}</text>
<text x="32" y="246" font-family="DejaVu Sans" font-size="16">scientific_execution=partial</text>
</svg>
"""
    return text.encode("utf-8")


def _snapshot(
    root: Path,
    version: int,
    cases: list[dict[str, Any]],
    attempts: list[dict[str, Any]],
    manifest_sha: str,
    subplans_sha: str,
    pending: bool,
) -> None:
    state_root = root / "states" / f"{version:08d}"
    case_rows = []
    for case in cases:
        case_rows.append(
            {
                "schema_version": "varp.g10.case-state.v1",
                "case_id": case["case_id"],
                "ordinal": case["ordinal"],
                "status": "pending" if pending else case["status"],
                "attempts": 0 if pending else 1,
            }
        )
    attempt_rows = [] if pending else attempts
    summary = {
        "schema_version": "varp.g10.summary.v1",
        "total": len(cases),
        "pending": len(cases) if pending else 0,
        "invalid_config": (
            0 if pending else sum(c["status"] == "invalid_config" for c in cases)
        ),
        "unsupported_backend": (
            0
            if pending
            else sum(c["status"] == "unsupported_backend" for c in cases)
        ),
        "scientific_execution": "partial",
    }
    def emit(staging: Path) -> None:
        write_atomic(staging / "cases.jsonl", _jsonl_bytes(case_rows))
        write_atomic(staging / "attempts.jsonl", _jsonl_bytes(attempt_rows))
        write_canonical(staging / "summary.json", summary)
        write_canonical(
            staging / "state.json",
            {
                "schema_version": "varp.g10.state.v1",
                "version": version,
                "parent": None if version == 0 else version - 1,
                "matrix_manifest_sha256": manifest_sha,
                "subplans_sha256": subplans_sha,
                "cases_sha256": sha256_file(staging / "cases.jsonl"),
                "attempts_sha256": sha256_file(staging / "attempts.jsonl"),
                "summary_sha256": sha256_file(staging / "summary.json"),
            },
        )

    with _manager_lock(root / ".state-manager.lock"):
        _manager_publish_directory(state_root, emit)


def _reference_fixture(root: Path, target: Path, run_id: str) -> list[dict[str, Any]]:
    """Run a fresh real G08 reference fixture and copy its closed inventory."""

    workbench_root = root / "results/workbench"
    if workbench_root.exists():
        shutil.rmtree(workbench_root)
    result = Workbench(root).run(BASE, run_id)
    run_root = root / result["root"]
    shutil.copytree(run_root, target)
    inventory = [
        {
            "path": relative,
            "byte_count": (target / relative).stat().st_size,
            "sha256": sha256_file(target / relative),
        }
        for relative in _all_regular_files(target)
    ]
    shutil.rmtree(workbench_root)
    return inventory


def _probe_attempt_checksum(path: Path) -> None:
    lines = []
    for relative in _all_regular_files(path):
        if relative == "checksums.sha256":
            continue
        lines.append(f"{sha256_file(path / relative)}  {relative}\n")
    write_atomic(path / "checksums.sha256", "".join(lines).encode())


def _probe_transition(probe: Path, version: int, status: str) -> None:
    def emit(state: Path) -> None:
        write_canonical(
            state / "state.json",
            {
                "schema_version": "varp.g10.probe-state.v1",
                "version": version,
                "parent": None if version == 0 else version - 1,
                "status": status,
            },
        )

    _manager_publish_directory(
        probe / "states" / f"{version:08d}", emit
    )


def _probe_failpoint_phase(
    probe: Path,
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> None:
    """Durably reserve and transition, then enact the one-shot interruption."""

    attempts = probe / "attempts"
    with _manager_lock(probe / ".manager.lock"):
        logical, physical, previous = _manager_reserve(
            attempts,
            physical=True,
            resume_context_sha256=resume_context_sha256,
        )
        if (logical, physical, previous) != (0, "00000000", None):
            raise ValueError("G10 interruption reservation mismatch")
        _probe_transition(probe, 0, "running")
        raise _ProbeInterrupted(
            "after_probe_physical_reservation_before_trace"
        )


def _probe_reconcile_interrupted(
    probe: Path,
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> dict[str, Any]:
    """Separate resume phase: convert a durable orphan reservation to attempt."""

    attempts = probe / "attempts"
    with _manager_lock(probe / ".manager.lock"):
        recovery, value = _manager_recover(
            attempts, resume_context_sha256
        )
        if recovery == "published":
            return value
        if recovery != "reserved":
            raise ValueError("G10 manager expected pending interruption")
        logical = value["logical_attempt"]
        physical = value["physical_reservation"]
        previous = value["previous_digest"]
        if (logical, physical, previous) != (0, "00000000", None):
            raise ValueError("G10 interrupted reservation mismatch")
        record = _probe_attempt_record(
            logical,
            "process_interrupted",
            previous,
            resume_context_sha256,
        )

        def emit(attempt: Path) -> None:
            write_canonical(attempt / "attempt.json", record)
            write_atomic(
                attempt / "events.jsonl",
                _jsonl_bytes(
                    [
                        {
                            "schema_version": "varp.g10.probe-event.v1",
                            "index": 0,
                            "stage": "trace",
                            "status": "start",
                        },
                        {
                            "schema_version": "varp.g10.probe-event.v1",
                            "index": 1,
                            "stage": "trace",
                            "status": "fail",
                            "error_code": "PROCESS_INTERRUPTED",
                        },
                    ]
                ),
            )
            write_canonical(
                attempt / "error.json",
                {
                    "schema_version": "varp.g10.probe-error.v1",
                    "error_code": "PROCESS_INTERRUPTED",
                    "failpoint": (
                        "after_probe_physical_reservation_before_trace"
                    ),
                },
            )

        _manager_publish_directory(attempts / "00000000", emit)
        _manager_complete_reservation(attempts, logical)
        return record


def _operations_probe(
    root: Path,
    output: Path,
    resume_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    (root / "build").mkdir(exist_ok=True)
    probe = output / "operations_probe"
    (probe / "states").mkdir(parents=True)
    attempts = probe / "attempts"
    attempts.mkdir()
    binding = {
        "fixture": "g08_reference",
        "purpose": "g10_resume_probe",
        "version": "1",
    }
    binding_sha = _json_digest(binding)
    if resume_context is None:
        resume_context = {
            "schema_version": "varp.g10.resume-context.test.v1"
        }
    resume_context_sha = _json_digest(resume_context)
    write_canonical(
        probe / "binding.json",
        {
            "schema_version": "varp.g10.probe-binding.v1",
            **binding,
            "sha256": binding_sha,
            "resume_context": resume_context,
            "resume_context_sha256": resume_context_sha,
        },
    )

    first = attempts / "00000000"
    try:
        _probe_failpoint_phase(probe, resume_context_sha)
    except _ProbeInterrupted:
        pass
    else:
        raise ValueError("G10 failpoint was not enacted")
    first_record = _probe_reconcile_interrupted(
        probe, resume_context_sha
    )

    second = attempts / "00000001"
    with _manager_lock(probe / ".manager.lock"):
        logical, physical, previous = _manager_reserve(
            attempts,
            physical=True,
            resume_context_sha256=resume_context_sha,
        )
        if (
            logical,
            physical,
            previous,
        ) != (1, "00000001", first_record["digest"]):
            raise ValueError("G10 resume reconciliation mismatch")
        second_record = _probe_attempt_record(
            logical,
            "succeeded_reference",
            previous,
            resume_context_sha,
        )
        resumed_inventory: list[dict[str, Any]] = []

        def emit_resumed(attempt: Path) -> None:
            nonlocal resumed_inventory
            write_canonical(attempt / "attempt.json", second_record)
            write_atomic(
                attempt / "events.jsonl",
                _jsonl_bytes(
                    [
                        {
                            "schema_version": "varp.g10.probe-event.v1",
                            "index": 0,
                            "stage": "reference",
                            "status": "start",
                        },
                        {
                            "schema_version": "varp.g10.probe-event.v1",
                            "index": 1,
                            "stage": "reference",
                            "status": "pass",
                        },
                    ]
                ),
            )
            resumed_inventory = _reference_fixture(
                root, attempt / "reference", "g10-resume-probe"
            )

        _manager_publish_directory(second, emit_resumed)
        _manager_complete_reservation(attempts, logical)
        _probe_transition(probe, 1, "succeeded_reference")
    uninterrupted_tmp = Path(
        tempfile.mkdtemp(prefix="g10-uninterrupted-", dir=root / "build")
    )
    try:
        uninterrupted_inventory = _reference_fixture(
            root, uninterrupted_tmp / "reference", "g10-resume-probe"
        )
        if resumed_inventory != uninterrupted_inventory:
            raise ValueError("G10 uninterrupted probe differs")
    finally:
        shutil.rmtree(uninterrupted_tmp)
    write_canonical(
        probe / "uninterrupted.json",
        {
            "schema_version": "varp.g10.uninterrupted.v1",
            "inventory": uninterrupted_inventory,
            "equal_to_attempt": "00000001",
            "run_identity_sha256": sha256_file(
                second / "reference/manifest.json"
            ),
            "config_identity_sha256": sha256_file(
                second / "reference/config.resolved.json"
            ),
            "correctness_identity_sha256": sha256_file(
                second / "reference/correctness.json"
            ),
        },
    )
    write_canonical(
        probe / "resume.json",
        {
            "schema_version": "varp.g10.resume.v1",
            "binding_sha256": binding_sha,
            "resume_context_sha256": resume_context_sha,
            "failpoint": "after_probe_physical_reservation_before_trace",
            "attempts": ["00000000", "00000001"],
            "states": ["00000000", "00000001"],
            "event_prefix_sha256": [
                sha256_file(first / "events.jsonl"),
                sha256_file(second / "events.jsonl"),
            ],
            "final_status": "succeeded_reference",
        },
    )
    _terminal_failure_probe(
        probe / "terminal_failure", resume_context_sha
    )
    _write_recursive_checksums(probe)
    return {
        "binding_sha256": binding_sha,
        "resume_context_sha256": resume_context_sha,
        "interrupted_attempt": "00000000",
        "successful_attempt": "00000001",
        "uninterrupted_equal": True,
        "terminal_failure": "execution_failed",
    }


def _terminal_failure_probe(
    root: Path,
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> None:
    root.mkdir()
    write_canonical(
        root / "binding.json",
        {
            "schema_version": "varp.g10.failure-probe-binding.v1",
            "fixture": "terminal_failure",
            "resume_context_sha256": resume_context_sha256,
        },
    )
    attempts = root / "attempts"
    with _manager_lock(root / ".manager.lock"):
        logical, physical, previous = _manager_reserve(
            attempts,
            physical=True,
            resume_context_sha256=resume_context_sha256,
        )
        if (logical, physical, previous) != (0, "00000000", None):
            raise ValueError("G10 failure reservation mismatch")

        _probe_transition(root, 0, "running")
        capture: dict[str, Any] = {}
        try:
            _terminal_failure_adapter(capture)
        except RuntimeError as error:
            if str(error) != "PROBE_RUNTIME_FAILURE":
                raise
        attempt_record = _probe_attempt_record(
            logical,
            "execution_failed",
            previous,
            resume_context_sha256,
        )
        payload_digest = ""

        def emit_failure(attempt: Path) -> None:
            nonlocal payload_digest
            failure = attempt / "failure"
            simulator = failure / "simulator/files"
            simulator.mkdir(parents=True)
            write_canonical(attempt / "attempt.json", attempt_record)
            write_atomic(
                attempt / "events.jsonl",
                _jsonl_bytes(
                    [
                        {
                            "schema_version": "varp.g10.probe-event.v1",
                            "index": 0,
                            "stage": "backend",
                            "status": "start",
                        },
                        {
                            "schema_version": "varp.g10.probe-event.v1",
                            "index": 1,
                            "stage": "backend",
                            "status": "fail",
                            "error_code": "PROBE_RUNTIME_FAILURE",
                        },
                    ]
                ),
            )
            write_atomic(attempt / "stdout.log", capture["stdout"])
            write_atomic(attempt / "stderr.log", b"PROBE_RUNTIME_FAILURE\n")
            payloads = {
                "error.json": {
                    "schema_version": "varp.g10.error.v1",
                    "error_code": "PROBE_RUNTIME_FAILURE",
                },
                "backend.json": {
                    "schema_version": "varp.g10.backend.v1",
                    "name": "probe",
                },
                "config.resolved.json": {
                    "schema_version": "varp.g10.probe-config.v1",
                    "fixture": True,
                },
                "rtl.json": {
                    "schema_version": "varp.g10.rtl.v1",
                    "applicable": False,
                },
                "dramsim.json": {
                    "schema_version": "varp.g10.dram.v1",
                    "applicable": False,
                },
                "counters.partial.json": capture["counters"],
                "queues.partial.json": capture["queues"],
            }
            for name, value in payloads.items():
                write_canonical(failure / name, value)
            write_atomic(
                failure / "raw_events.partial.csv",
                capture["raw_events"],
            )
            write_atomic(simulator / "probe.log", b"PROBE_RUNTIME_FAILURE\n")
            write_canonical(
                failure / "simulator/inventory.json",
                {
                    "schema_version": (
                        "varp.g10.simulator-inventory.v1"
                    ),
                    "version": "probe.v1",
                    "files": [
                        {
                            "path": "probe.log",
                            "byte_count": (
                                simulator / "probe.log"
                            ).stat().st_size,
                            "sha256": sha256_file(
                                simulator / "probe.log"
                            ),
                            "role": "terminal log",
                        }
                    ],
                },
            )
            payload_digest = _json_digest(
                [
                    {
                        "path": relative,
                        "sha256": sha256_file(failure / relative),
                    }
                    for relative in _all_regular_files(failure)
                ]
            )
            write_canonical(
                attempt / "artifact_manifest.json",
                {
                    "schema_version": "varp.g10.artifact.v1",
                    "status": "execution_failed",
                    "payload": "failure",
                    "payload_sha256": payload_digest,
                    "inventory": _artifact_inventory(attempt),
                },
            )

        _manager_publish_directory(
            attempts / "00000000", emit_failure
        )
        _manager_complete_reservation(attempts, logical)
        _probe_transition(root, 1, "execution_failed")
    write_canonical(
        root / "failure.json",
        {
            "schema_version": "varp.g10.failure-probe.v1",
            "attempt": "00000000",
            "physical_reservation": "00000000",
            "terminal_event": "PROBE_RUNTIME_FAILURE",
            "attempt_chain_digest": attempt_record["digest"],
            "failure_payload_digest": payload_digest,
        },
    )
    _write_recursive_checksums(root)


def _hypotheses() -> list[dict[str, str]]:
    rows = (
        (
            "S",
            "A–E may change latency, bandwidth, and starvation",
            "matched distributions are equal",
            "E01 linear structure presets at each workload",
            "projection latency; effective bandwidth; starvation ratio; channel busy ratio; row-hit ratio",
            "A→B; B→C; C→D; D→E only",
        ),
        (
            "C",
            "more channels may reduce latency/starvation and raise bandwidth",
            "channel count produces no change",
            "direct-DDR A/1, B/2, and B/4 presets",
            "projection latency; effective bandwidth; starvation ratio; channel busy",
            "each channel preset against the other direct-DDR presets",
        ),
        (
            "R",
            "registered DDR profile choice may change memory service",
            "profile choice produces no change",
            "complete registered profile tuples",
            "projection latency; effective bandwidth; channel busy",
            "each complete profile versus 1600; no rate-only attribution",
        ),
        (
            "QD",
            "depth may reduce wait until saturation",
            "queue depth produces no change",
            "D control anchor with queue depth varied",
            "queue wait p50/p95/max; mean/peak occupancy; effective bandwidth; projection latency",
            "each depth versus 8",
        ),
        (
            "QP",
            "scheduling may change wait tail without changing correctness",
            "queue policy produces no change",
            "D control anchor with queue policy varied",
            "queue wait p50/p95/max; occupancy; effective bandwidth",
            "each policy versus fifo",
        ),
        (
            "M",
            "mapping may change row locality and channel balance",
            "mapping produces no change",
            "D control anchor with mapping varied",
            "row-hit ratio; bank conflicts; per-channel transaction balance; requests completed",
            "each mapping versus burst_interleaved",
        ),
        (
            "P",
            "prefetch may reduce starvation at traffic and pressure cost",
            "prefetch produces no change",
            "bundled D/none and E/non-none presets",
            "starvation ratio; prefetch useful/wasted/deduplicated; queue occupancy",
            "each policy versus none",
        ),
        (
            "L",
            "link count and width may relieve link limits",
            "link grid produces no change",
            "bundled C/count1 and D/count2-or-4 presets",
            "effective bandwidth; link wait; wire busy; payload efficiency",
            "each grid cell versus 2×128",
        ),
        (
            "LL",
            "latency may increase link and projection delay",
            "link latency produces no change",
            "D control anchor with fixed latency varied",
            "link wait; projection latency",
            "each value versus 2",
        ),
        (
            "LF",
            "FIFO depth may reduce receiver stalls",
            "FIFO depth produces no change",
            "D control anchor with credit depth fixed at 2",
            "RX FIFO stall; projection latency",
            "each value versus 4",
        ),
        (
            "CR",
            "demand rate may change starvation",
            "consumer rate produces no change",
            "D control anchor with consumer rate varied",
            "starvation cycles/ratio; delivered bandwidth",
            "each value versus 16/1",
        ),
        (
            "LR",
            "faster simulated link clock may reduce wait",
            "link period produces no change",
            "D control anchor with link period varied",
            "link wait; projection latency; delivered bandwidth",
            "each period versus 10,000,000 fs",
        ),
    )
    return [
        {
            "family": family,
            "alternative": alternative,
            "null": null,
            "control": control,
            "primary_metrics": metrics,
            "permitted_comparison": comparison,
        }
        for family, alternative, null, control, metrics, comparison in rows
    ]


def _hypothesis() -> str:
    lines = [
        "# G10 Pre-registered Matrix Hypotheses",
        "",
        "| Family | Alternative | Null | Control | Primary metrics | Permitted comparison |",
        "|---|---|---|---|---|---|",
    ]
    for row in _hypotheses():
        lines.append(
            "| {family} | {alternative} | {null} | {control} | "
            "{primary_metrics} | {permitted_comparison} |".format(**row)
        )
    lines.extend(
        [
            "",
            "A failed or unsupported child cannot decide either hypothesis.",
            "This matrix/operations delivery records capability gaps only and "
            "makes no timing, bandwidth, architecture-winner, materiality, "
            "significance, or physical-performance claim.",
            "",
        ]
    )
    return "\n".join(lines)


def _report(cases: list[dict[str, Any]], manifest_sha: str) -> str:
    invalid = sum(c["status"] == "invalid_config" for c in cases)
    unsupported = len(cases) - invalid
    hypothesis_by_family = {
        row["family"]: row for row in _hypotheses()
    }
    gap_lines = [
        "| Family | Invalid | Unsupported | Missing configuration/backend | "
        "Registered primary metrics | Deltas |",
        "|---|---:|---:|---|---|---|",
    ]
    for family in (
        "S",
        "C",
        "R",
        "QD",
        "QP",
        "M",
        "P",
        "L",
        "LL",
        "LF",
        "CR",
        "LR",
    ):
        family_cases = [row for row in cases if row["family"] == family]
        family_invalid = sum(
            row["status"] == "invalid_config" for row in family_cases
        )
        family_unsupported = len(family_cases) - family_invalid
        if family == "R":
            missing = (
                "DDR-800/1066 registered profiles and a qualifying unified "
                "timing backend"
            )
        elif family in {"M", "P"}:
            missing = (
                "contract-named plugins where invalid and a qualifying "
                "unified timing backend"
            )
        else:
            missing = "qualifying unified G10 timing backend"
        gap_lines.append(
            f"| {family} | {family_invalid} | {family_unsupported} | "
            f"{missing} | "
            f"{hypothesis_by_family[family]['primary_metrics']} | "
            "not_observed |"
        )
    gaps = "\n".join(gap_lines)
    return f"""# G10 Experiment Matrix Operations Evidence

## Outcome

- Matrix and operations gate: **pass**
- Scientific execution gate: **partial**
- G10 overall: **incomplete**
- Levels / cells / children: 56 / 66 / 990
- Invalid configurations: {invalid}
- Unsupported backends: {unsupported}
- Numeric scientific observations: 0
- Matrix manifest SHA-256: `{manifest_sha}`

All failed and unsupported configurations are preserved.  Existing G04-G06
artifacts are capability references only and were not promoted or multiplied.

## Unresolved families and missing observations

{gaps}

There are no lower/equal/higher descriptive deltas because no permitted
comparison has complete full observations.

## Claim boundary

This bundle establishes deterministic matrix expansion, capability
classification, failure preservation, append-only state/attempt records,
resume/recovery plumbing, aggregation, and independent replay validation.
It does not establish an A-E performance comparison, timing, bandwidth,
utilization, queue, mapping, prefetch, consumer, or physical result.
"""


def produce(output: Path, commit: str, root: Path = ROOT) -> Path:
    if require_clean_source(root) != commit:
        raise ValueError("G10 producer commit mismatch")
    output_path, _ = project_relative_path(root, output, absent=True)
    spec, cases = expand_cases(root)
    spec_sha = _json_digest(spec)
    subplans = []
    for index, start in enumerate(range(0, len(cases), 198)):
        rows = cases[start : start + 198]
        plan = {
            "schema_version": "varp.g10.subplan.v1",
            "subplan_id": f"subplan-{index:02d}",
            "matrix_spec_sha256": spec_sha,
            "first_ordinal": start,
            "case_ids": [row["case_id"] for row in rows],
        }
        subplans.append(plan)
    manifest_without_digest = {
        "schema_version": "varp.g10.manifest.v1",
        "contract_version": CONTRACT_VERSION,
        "producer_commit": commit,
        "matrix_spec_sha256": spec_sha,
        "spec": spec,
        "hypothesis_text": _hypothesis(),
        "hypothesis_sha256": sha256_bytes(_hypothesis().encode()),
        "ordered_case_ids": [row["case_id"] for row in cases],
        "subplans": [
            {
                "subplan_id": plan["subplan_id"],
                "sha256": _json_digest(plan),
                "count": len(plan["case_ids"]),
            }
            for plan in subplans
        ],
        "counts": {
            "levels": 56,
            "cells": 66,
            "children": 990,
            "invalid_config": 135,
            "unsupported_backend": 855,
            "numeric": 0,
        },
        "gates": {
            "matrix_operations": "pass",
            "scientific_execution": "partial",
            "g10_complete": False,
        },
    }
    manifest_sha = _json_digest(manifest_without_digest)
    manifest = {
        **manifest_without_digest,
        "matrix_manifest_sha256": manifest_sha,
    }
    resume_context = _resume_context(
        root, commit, manifest_sha, spec_sha
    )
    resume_context_sha = _json_digest(resume_context)
    output_path.mkdir(parents=True)
    write_canonical(
        output_path / "clean_source_manifest.json",
        {
            "schema_version": "varp.g10.source.v1",
            "producer_commit": commit,
            "contract_version": CONTRACT_VERSION,
            "contract_sha256": _contract_sha(root),
            "inputs": source_inputs(root, commit),
        },
    )
    write_canonical(
        output_path / "environment.json",
        {
            "schema_version": "varp.g10.environment.v1",
            "python": platform.python_version(),
            "platform": platform.system(),
            "locale": "C",
        },
    )
    write_atomic(output_path / "hypothesis.md", _hypothesis().encode())
    write_canonical(output_path / "matrix_manifest.json", manifest)
    write_atomic(output_path / "cases.csv", _case_csv(cases))
    output_path.joinpath("subplans").mkdir()
    for plan in subplans:
        plan_root = output_path / "subplans" / plan["subplan_id"]
        plan_root.mkdir()
        write_canonical(plan_root / "plan.json", plan)
        write_atomic(
            plan_root / "cases.sha256",
            "".join(f"{case_id}\n" for case_id in plan["case_ids"]).encode(),
        )
    attempts = [
        _write_case(output_path, case, resume_context_sha)
        for case in cases
    ]
    write_atomic(output_path / "attempts.jsonl", _jsonl_bytes(attempts))
    write_atomic(output_path / "aggregate_metrics.csv", _aggregate(cases))
    subplans_sha = _json_digest(manifest["subplans"])
    _snapshot(
        output_path,
        0,
        cases,
        attempts,
        manifest_sha,
        subplans_sha,
        pending=True,
    )
    _snapshot(
        output_path,
        1,
        cases,
        attempts,
        manifest_sha,
        subplans_sha,
        pending=False,
    )
    component = {}
    for goal, relative in (
        ("G04", "results/runs/g04-memory-fpga"),
        ("G05", "results/runs/g05-chip-link"),
        ("G06", "results/runs/g06-dramsim-cosim"),
    ):
        component[goal] = {
            "path": relative,
            "manifest_sha256": sha256_file(root / relative / "manifest.json"),
            "capability_only": True,
        }
    write_canonical(
        output_path / "component_evidence.json",
        {
            "schema_version": "varp.g10.component-evidence.v1",
            "components": component,
        },
    )
    resume = _operations_probe(root, output_path, resume_context)
    write_canonical(
        output_path / "resume_evidence.json",
        {"schema_version": "varp.g10.resume-evidence.v1", **resume},
    )
    write_atomic(output_path / "capability_matrix.svg", _svg(cases))
    write_atomic(output_path / "report.md", _report(cases, manifest_sha).encode())
    claim = root / CLAIM_AUDIT
    if claim.is_file():
        shutil.copyfile(claim, output_path / "claim_audit.md")
    else:
        write_atomic(
            output_path / "claim_audit.md",
            b"# G10 Claim Audit\n\nMatrix operations only; scientific execution partial.\n",
        )
    _write_recursive_checksums(output_path)
    return output_path


def _verify_case(
    bundle: Path,
    expected: dict[str, Any],
    observed_row: dict[str, str],
    resume_context_sha256: str = TEST_RESUME_CONTEXT_SHA256,
) -> dict[str, Any]:
    case_id = expected["case_id"]
    case_root = bundle / "cases" / case_id
    if {p.name for p in case_root.iterdir()} != {
        "input.json",
        "case.json",
        "attempts",
    }:
        raise ValueError(f"G10 case inventory mismatch: {case_id}")
    if strict_json_bytes((case_root / "input.json").read_bytes()) != expected[
        "attempted_input"
    ]:
        raise ValueError(f"G10 case input mismatch: {case_id}")
    expected_case = {
        key: expected[key]
        for key in (
            "ordinal",
            "case_id",
            "family",
            "level",
            "workload",
            "seed",
            "repetition",
            "disposition",
            "status",
            "error_code",
            "reason",
            "attempted_input_sha256",
            "resolved_config_sha256",
        )
    }
    if strict_json_bytes((case_root / "case.json").read_bytes()) != expected_case:
        raise ValueError(f"G10 case metadata mismatch: {case_id}")
    if {p.name for p in (case_root / "attempts").iterdir()} != {"00000000"}:
        raise ValueError(f"G10 logical attempt inventory mismatch: {case_id}")
    attempt_root = case_root / "attempts/00000000"
    payload = (
        "error.json"
        if expected["status"] == "invalid_config"
        else "unsupported.json"
    )
    if {p.name for p in attempt_root.iterdir()} != {
        "attempt.json",
        "events.jsonl",
        "stdout.log",
        "stderr.log",
        "artifact_manifest.json",
        payload,
        "checksums.sha256",
    }:
        raise ValueError(f"G10 attempt inventory mismatch: {case_id}")
    _verify_recursive_checksums(attempt_root)
    attempt = strict_json_bytes((attempt_root / "attempt.json").read_bytes())
    if attempt != _attempt_record(expected, resume_context_sha256):
        raise ValueError(f"G10 attempt record mismatch: {case_id}")
    _verify_digest_record(attempt, f"attempt {case_id}")
    if _read_jsonl(attempt_root / "events.jsonl") != _events(expected):
        raise ValueError(f"G10 event ledger mismatch: {case_id}")
    if (attempt_root / "stdout.log").read_bytes() or (
        attempt_root / "stderr.log"
    ).read_bytes():
        raise ValueError(f"G10 classification log mismatch: {case_id}")
    if expected["status"] == "invalid_config":
        expected_payload = {
            "schema_version": "varp.g10.error.v1",
            "status": "error",
            "error_code": expected["error_code"],
            "stage": "config",
            "message": expected["reason"],
            "attempted_input_sha256": expected["attempted_input_sha256"],
        }
    else:
        expected_payload = {
            "schema_version": "varp.g10.unsupported.v1",
            "status": "unsupported_backend",
            "reason": expected["reason"],
            "resolved_config_sha256": expected["resolved_config_sha256"],
            "required_evidence": "succeeded_full",
        }
    if strict_json_bytes((attempt_root / payload).read_bytes()) != expected_payload:
        raise ValueError(f"G10 terminal payload mismatch: {case_id}")
    expected_artifact = {
        "schema_version": "varp.g10.artifact.v1",
        "case_id": case_id,
        "status": expected["status"],
        "payload": payload,
        "payload_sha256": sha256_file(attempt_root / payload),
        "inventory": _artifact_inventory(attempt_root),
    }
    if strict_json_bytes(
        (attempt_root / "artifact_manifest.json").read_bytes()
    ) != expected_artifact:
        raise ValueError(f"G10 artifact manifest mismatch: {case_id}")
    return attempt


def _verify_subplans(
    bundle: Path, cases: list[dict[str, Any]], spec_sha: str
) -> None:
    root = bundle / "subplans"
    expected_names = {f"subplan-{index:02d}" for index in range(5)}
    if {path.name for path in root.iterdir()} != expected_names:
        raise ValueError("G10 subplan inventory mismatch")
    union: list[str] = []
    for index, start in enumerate(range(0, len(cases), 198)):
        name = f"subplan-{index:02d}"
        plan_root = root / name
        if {path.name for path in plan_root.iterdir()} != {
            "plan.json",
            "cases.sha256",
        }:
            raise ValueError(f"G10 {name} file inventory mismatch")
        ids = [row["case_id"] for row in cases[start : start + 198]]
        expected = {
            "schema_version": "varp.g10.subplan.v1",
            "subplan_id": name,
            "matrix_spec_sha256": spec_sha,
            "first_ordinal": start,
            "case_ids": ids,
        }
        if strict_json_bytes((plan_root / "plan.json").read_bytes()) != expected:
            raise ValueError(f"G10 {name} plan mismatch")
        if (plan_root / "cases.sha256").read_bytes() != "".join(
            f"{case_id}\n" for case_id in ids
        ).encode():
            raise ValueError(f"G10 {name} ordered ID list mismatch")
        union.extend(ids)
    if union != [row["case_id"] for row in cases] or len(set(union)) != 990:
        raise ValueError("G10 subplan ordered union mismatch")


def _verify_state(
    bundle: Path,
    version: int,
    cases: list[dict[str, Any]],
    attempts: list[dict[str, Any]],
    manifest_sha: str,
    subplans_sha: str,
) -> None:
    state_root = bundle / "states" / f"{version:08d}"
    if {path.name for path in state_root.iterdir()} != {
        "state.json",
        "cases.jsonl",
        "attempts.jsonl",
        "summary.json",
        "checksums.sha256",
    }:
        raise ValueError(f"G10 state {version} inventory mismatch")
    _verify_recursive_checksums(state_root)
    pending = version == 0
    expected_cases = [
        {
            "schema_version": "varp.g10.case-state.v1",
            "case_id": case["case_id"],
            "ordinal": case["ordinal"],
            "status": "pending" if pending else case["status"],
            "attempts": 0 if pending else 1,
        }
        for case in cases
    ]
    if _read_jsonl(state_root / "cases.jsonl") != expected_cases:
        raise ValueError(f"G10 state {version} case snapshot mismatch")
    expected_attempts = [] if pending else attempts
    if _read_jsonl(state_root / "attempts.jsonl") != expected_attempts:
        raise ValueError(f"G10 state {version} attempt snapshot mismatch")
    expected_summary = {
        "schema_version": "varp.g10.summary.v1",
        "total": 990,
        "pending": 990 if pending else 0,
        "invalid_config": 0 if pending else 135,
        "unsupported_backend": 0 if pending else 855,
        "scientific_execution": "partial",
    }
    if strict_json_bytes(
        (state_root / "summary.json").read_bytes()
    ) != expected_summary:
        raise ValueError(f"G10 state {version} summary mismatch")
    expected_state = {
        "schema_version": "varp.g10.state.v1",
        "version": version,
        "parent": None if version == 0 else version - 1,
        "matrix_manifest_sha256": manifest_sha,
        "subplans_sha256": subplans_sha,
        "cases_sha256": sha256_file(state_root / "cases.jsonl"),
        "attempts_sha256": sha256_file(state_root / "attempts.jsonl"),
        "summary_sha256": sha256_file(state_root / "summary.json"),
    }
    if strict_json_bytes((state_root / "state.json").read_bytes()) != expected_state:
        raise ValueError(f"G10 state {version} binding mismatch")


def verify(bundle: Path, root: Path = ROOT) -> dict[str, Any]:
    bundle_path, _ = project_relative_path(root, bundle, must_exist=True)
    if {path.name for path in bundle_path.iterdir()} != TOP_ENTRIES:
        raise ValueError("G10 top inventory mismatch")
    checksum_count = _verify_recursive_checksums(bundle_path)
    source = strict_json_bytes(
        (bundle_path / "clean_source_manifest.json").read_bytes()
    )
    commit = source["producer_commit"]
    expected_source = {
        "schema_version": "varp.g10.source.v1",
        "producer_commit": commit,
        "contract_version": CONTRACT_VERSION,
        "contract_sha256": _contract_sha(root),
        "inputs": source_inputs(root, commit),
    }
    if source != expected_source:
        raise ValueError("G10 source closure mismatch")
    spec, cases = expand_cases(root)
    manifest = strict_json_bytes(
        (bundle_path / "matrix_manifest.json").read_bytes()
    )
    if manifest["spec"] != spec:
        raise ValueError("G10 matrix spec mismatch")
    manifest_copy = dict(manifest)
    manifest_sha = manifest_copy.pop("matrix_manifest_sha256")
    if _json_digest(manifest_copy) != manifest_sha:
        raise ValueError("G10 final manifest digest mismatch")
    if manifest["ordered_case_ids"] != [row["case_id"] for row in cases]:
        raise ValueError("G10 ordered case IDs mismatch")
    if manifest["hypothesis_text"] != _hypothesis() or manifest[
        "hypothesis_sha256"
    ] != sha256_bytes(_hypothesis().encode()):
        raise ValueError("G10 hypothesis binding mismatch")
    if manifest["gates"] != {
        "matrix_operations": "pass",
        "scientific_execution": "partial",
        "g10_complete": False,
    }:
        raise ValueError("G10 gate declaration mismatch")
    if manifest["counts"] != {
        "levels": 56,
        "cells": 66,
        "children": 990,
        "invalid_config": 135,
        "unsupported_backend": 855,
        "numeric": 0,
    }:
        raise ValueError("G10 manifest counts mismatch")
    if strict_json_bytes((bundle_path / "environment.json").read_bytes()) != {
        "schema_version": "varp.g10.environment.v1",
        "python": platform.python_version(),
        "platform": platform.system(),
        "locale": "C",
    }:
        raise ValueError("G10 environment mismatch")
    if (bundle_path / "hypothesis.md").read_bytes() != _hypothesis().encode():
        raise ValueError("G10 hypothesis mismatch")
    if (bundle_path / "claim_audit.md").read_bytes() != (
        root / CLAIM_AUDIT
    ).read_bytes():
        raise ValueError("G10 claim audit mismatch")
    if (bundle_path / "report.md").read_bytes() != _report(
        cases, manifest_sha
    ).encode():
        raise ValueError("G10 report replay mismatch")
    if {path.name for path in (bundle_path / "cases").iterdir()} != {
        row["case_id"] for row in cases
    }:
        raise ValueError("G10 case directory inventory mismatch")
    rows = _read_csv(bundle_path / "cases.csv")
    if tuple(rows[0]) != CASE_CSV_FIELDS or len(rows) != 990:
        raise ValueError("G10 cases CSV mismatch")
    expected_rows = list(
        csv.DictReader(io.StringIO(_case_csv(cases).decode(), newline=""))
    )
    if rows != expected_rows:
        raise ValueError("G10 cases CSV replay mismatch")
    resume_context = _resume_context(
        root,
        commit,
        manifest_sha,
        manifest["matrix_spec_sha256"],
    )
    resume_context_sha = _json_digest(resume_context)
    _verify_subplans(bundle_path, cases, manifest["matrix_spec_sha256"])
    expected_subplans = []
    for index, start in enumerate(range(0, len(cases), 198)):
        plan = strict_json_bytes(
            (
                bundle_path
                / "subplans"
                / f"subplan-{index:02d}"
                / "plan.json"
            ).read_bytes()
        )
        expected_subplans.append(
            {
                "subplan_id": f"subplan-{index:02d}",
                "sha256": _json_digest(plan),
                "count": len(cases[start : start + 198]),
            }
        )
    if manifest["subplans"] != expected_subplans:
        raise ValueError("G10 manifest subplan binding mismatch")
    attempts = [
        _verify_case(
            bundle_path,
            expected,
            observed,
            resume_context_sha,
        )
        for expected, observed in zip(cases, rows, strict=True)
    ]
    if _read_jsonl(bundle_path / "attempts.jsonl") != attempts:
        raise ValueError("G10 top attempt ledger mismatch")
    aggregate = _read_csv(bundle_path / "aggregate_metrics.csv")
    expected_aggregate = list(
        csv.DictReader(
            io.StringIO(_aggregate(cases).decode("utf-8"), newline="")
        )
    )
    if aggregate != expected_aggregate:
        raise ValueError("G10 aggregate replay mismatch")
    if (bundle_path / "capability_matrix.svg").read_bytes() != _svg(cases):
        raise ValueError("G10 capability SVG mismatch")
    if {path.name for path in (bundle_path / "states").iterdir()} != {
        "00000000",
        "00000001",
    }:
        raise ValueError("G10 state sequence mismatch")
    for version in (0, 1):
        _verify_state(
            bundle_path,
            version,
            cases,
            attempts,
            manifest_sha,
            _json_digest(manifest["subplans"]),
        )
    component = strict_json_bytes(
        (bundle_path / "component_evidence.json").read_bytes()
    )
    expected_components = {}
    for goal, relative in (
        ("G04", "results/runs/g04-memory-fpga"),
        ("G05", "results/runs/g05-chip-link"),
        ("G06", "results/runs/g06-dramsim-cosim"),
    ):
        referenced = root / relative
        _verify_recursive_checksums(referenced)
        expected_components[goal] = {
            "path": relative,
            "manifest_sha256": sha256_file(referenced / "manifest.json"),
            "capability_only": True,
        }
    if component != {
        "schema_version": "varp.g10.component-evidence.v1",
        "components": expected_components,
    }:
        raise ValueError("G10 component evidence mismatch")
    _verify_probe(bundle_path / "operations_probe", resume_context)
    binding_sha = _json_digest(
        {
            "fixture": "g08_reference",
            "purpose": "g10_resume_probe",
            "version": "1",
        }
    )
    if strict_json_bytes(
        (bundle_path / "resume_evidence.json").read_bytes()
    ) != {
        "schema_version": "varp.g10.resume-evidence.v1",
        "binding_sha256": binding_sha,
        "resume_context_sha256": resume_context_sha,
        "interrupted_attempt": "00000000",
        "successful_attempt": "00000001",
        "uninterrupted_equal": True,
        "terminal_failure": "execution_failed",
    }:
        raise ValueError("G10 resume evidence mismatch")
    if "scientific_execution=partial" not in (
        bundle_path / "capability_matrix.svg"
    ).read_text(encoding="utf-8"):
        raise ValueError("G10 SVG claim boundary mismatch")
    return {
        "schema_version": "varp.g10.validation.v1",
        "status": "success",
        "producer_commit": commit,
        "levels": 56,
        "cells": 66,
        "children": 990,
        "invalid_config": 135,
        "unsupported_backend": 855,
        "numeric_observations": 0,
        "matrix_operations": "pass",
        "scientific_execution": "partial",
        "g10_complete": False,
        "checksums": checksum_count,
    }


def _verify_probe(
    probe: Path, expected_context: dict[str, Any] | None = None
) -> None:
    _verify_recursive_checksums(probe)
    if {p.name for p in probe.iterdir()} != {
        "binding.json",
        "states",
        "attempts",
        "resume.json",
        "uninterrupted.json",
        "terminal_failure",
        "checksums.sha256",
    }:
        raise ValueError("G10 operations probe inventory mismatch")
    first = probe / "attempts/00000000"
    second = probe / "attempts/00000001"
    if {path.name for path in (probe / "attempts").iterdir()} != {
        "00000000",
        "00000001",
    }:
        raise ValueError("G10 probe attempt sequence mismatch")
    if {path.name for path in first.iterdir()} != {
        "attempt.json",
        "events.jsonl",
        "error.json",
        "checksums.sha256",
    } or {path.name for path in second.iterdir()} != {
        "attempt.json",
        "events.jsonl",
        "reference",
        "checksums.sha256",
    }:
        raise ValueError("G10 probe attempt inventory mismatch")
    for attempt_root in (first, second):
        _verify_recursive_checksums(attempt_root)
    binding_payload = {
        "fixture": "g08_reference",
        "purpose": "g10_resume_probe",
        "version": "1",
    }
    binding_sha = _json_digest(binding_payload)
    observed_binding = strict_json_bytes(
        (probe / "binding.json").read_bytes()
    )
    if expected_context is None:
        expected_context = observed_binding.get("resume_context")
    context_sha = _json_digest(expected_context)
    if observed_binding != {
        "schema_version": "varp.g10.probe-binding.v1",
        **binding_payload,
        "sha256": binding_sha,
        "resume_context": expected_context,
        "resume_context_sha256": context_sha,
    }:
        raise ValueError("G10 probe binding mismatch")
    first_record = strict_json_bytes((first / "attempt.json").read_bytes())
    expected_first = _probe_attempt_record(
        0, "process_interrupted", None, context_sha
    )
    if first_record != expected_first:
        raise ValueError("G10 interrupted attempt mismatch")
    _verify_digest_record(first_record, "probe attempt 0")
    expected_first_events = [
        {
            "schema_version": "varp.g10.probe-event.v1",
            "index": 0,
            "stage": "trace",
            "status": "start",
        },
        {
            "schema_version": "varp.g10.probe-event.v1",
            "index": 1,
            "stage": "trace",
            "status": "fail",
            "error_code": "PROCESS_INTERRUPTED",
        },
    ]
    if _read_jsonl(first / "events.jsonl") != expected_first_events:
        raise ValueError("G10 interrupted event prefix mismatch")
    expected_error = {
        "schema_version": "varp.g10.probe-error.v1",
        "error_code": "PROCESS_INTERRUPTED",
        "failpoint": "after_probe_physical_reservation_before_trace",
    }
    if strict_json_bytes((first / "error.json").read_bytes()) != expected_error:
        raise ValueError("G10 interruption probe mismatch")
    second_record = strict_json_bytes((second / "attempt.json").read_bytes())
    expected_second = _probe_attempt_record(
        1,
        "succeeded_reference",
        expected_first["digest"],
        context_sha,
    )
    if second_record != expected_second:
        raise ValueError("G10 resumed attempt chain mismatch")
    _verify_digest_record(second_record, "probe attempt 1")
    expected_second_events = [
        {
            "schema_version": "varp.g10.probe-event.v1",
            "index": 0,
            "stage": "reference",
            "status": "start",
        },
        {
            "schema_version": "varp.g10.probe-event.v1",
            "index": 1,
            "stage": "reference",
            "status": "pass",
        },
    ]
    if _read_jsonl(second / "events.jsonl") != expected_second_events:
        raise ValueError("G10 resumed event prefix mismatch")
    reference = second / "reference"
    _verify_recursive_checksums(reference)
    if len(_all_regular_files(reference)) != 12:
        raise ValueError("G10 reference fixture inventory mismatch")
    uninterrupted = strict_json_bytes(
        (probe / "uninterrupted.json").read_bytes()
    )
    observed = [
        {
            "path": relative,
            "byte_count": (reference / relative).stat().st_size,
            "sha256": sha256_file(reference / relative),
        }
        for relative in _all_regular_files(reference)
    ]
    if uninterrupted != {
        "schema_version": "varp.g10.uninterrupted.v1",
        "inventory": observed,
        "equal_to_attempt": "00000001",
        "run_identity_sha256": sha256_file(reference / "manifest.json"),
        "config_identity_sha256": sha256_file(
            reference / "config.resolved.json"
        ),
        "correctness_identity_sha256": sha256_file(
            reference / "correctness.json"
        ),
    }:
        raise ValueError("G10 uninterrupted probe inventory mismatch")
    expected_resume = {
        "schema_version": "varp.g10.resume.v1",
        "binding_sha256": binding_sha,
        "resume_context_sha256": context_sha,
        "failpoint": "after_probe_physical_reservation_before_trace",
        "attempts": ["00000000", "00000001"],
        "states": ["00000000", "00000001"],
        "event_prefix_sha256": [
            sha256_file(first / "events.jsonl"),
            sha256_file(second / "events.jsonl"),
        ],
        "final_status": "succeeded_reference",
    }
    if strict_json_bytes((probe / "resume.json").read_bytes()) != expected_resume:
        raise ValueError("G10 resume binding mismatch")
    if {path.name for path in (probe / "states").iterdir()} != {
        "00000000",
        "00000001",
    }:
        raise ValueError("G10 probe state sequence mismatch")
    for version, status in enumerate(("running", "succeeded_reference")):
        state_root = probe / "states" / f"{version:08d}"
        if {path.name for path in state_root.iterdir()} != {
            "state.json",
            "checksums.sha256",
        }:
            raise ValueError("G10 probe state inventory mismatch")
        _verify_recursive_checksums(state_root)
        if strict_json_bytes((state_root / "state.json").read_bytes()) != {
            "schema_version": "varp.g10.probe-state.v1",
            "version": version,
            "parent": None if version == 0 else version - 1,
            "status": status,
        }:
            raise ValueError("G10 probe state mismatch")
    failure = probe / "terminal_failure"
    _verify_recursive_checksums(failure)
    if {path.name for path in failure.iterdir()} != {
        "binding.json",
        "states",
        "attempts",
        "failure.json",
        "checksums.sha256",
    }:
        raise ValueError("G10 terminal failure inventory mismatch")
    if strict_json_bytes((failure / "binding.json").read_bytes()) != {
        "schema_version": "varp.g10.failure-probe-binding.v1",
        "fixture": "terminal_failure",
        "resume_context_sha256": context_sha,
    }:
        raise ValueError("G10 terminal failure binding mismatch")
    if {path.name for path in (failure / "states").iterdir()} != {
        "00000000",
        "00000001",
    }:
        raise ValueError("G10 terminal failure state inventory mismatch")
    for version, status in enumerate(("running", "execution_failed")):
        failure_state = failure / "states" / f"{version:08d}"
        if {path.name for path in failure_state.iterdir()} != {
            "state.json",
            "checksums.sha256",
        }:
            raise ValueError("G10 terminal failure state inventory mismatch")
        _verify_recursive_checksums(failure_state)
        if strict_json_bytes((failure_state / "state.json").read_bytes()) != {
            "schema_version": "varp.g10.probe-state.v1",
            "version": version,
            "parent": None if version == 0 else version - 1,
            "status": status,
        }:
            raise ValueError("G10 terminal failure state mismatch")
    attempt = failure / "attempts/00000000"
    if {path.name for path in (failure / "attempts").iterdir()} != {
        "00000000"
    } or {path.name for path in attempt.iterdir()} != {
        "attempt.json",
        "events.jsonl",
        "stdout.log",
        "stderr.log",
        "artifact_manifest.json",
        "failure",
        "checksums.sha256",
    }:
        raise ValueError("G10 terminal failure attempt inventory mismatch")
    _verify_recursive_checksums(attempt)
    failure_attempt = strict_json_bytes((attempt / "attempt.json").read_bytes())
    expected_failure_attempt = _probe_attempt_record(
        0, "execution_failed", None, context_sha
    )
    if failure_attempt != expected_failure_attempt:
        raise ValueError("G10 terminal failure attempt mismatch")
    _verify_digest_record(failure_attempt, "terminal failure attempt")
    expected_failure_events = [
        {
            "schema_version": "varp.g10.probe-event.v1",
            "index": 0,
            "stage": "backend",
            "status": "start",
        },
        {
            "schema_version": "varp.g10.probe-event.v1",
            "index": 1,
            "stage": "backend",
            "status": "fail",
            "error_code": "PROBE_RUNTIME_FAILURE",
        },
    ]
    if _read_jsonl(attempt / "events.jsonl") != expected_failure_events:
        raise ValueError("G10 terminal failure event prefix mismatch")
    if (attempt / "stdout.log").read_bytes() != b"PROBE_BACKEND_STARTED\n" or (
        attempt / "stderr.log"
    ).read_bytes() != b"PROBE_RUNTIME_FAILURE\n":
        raise ValueError("G10 terminal failure wrapper log mismatch")
    payload_root = attempt / "failure"
    if {path.name for path in payload_root.iterdir()} != {
        "error.json",
        "backend.json",
        "config.resolved.json",
        "rtl.json",
        "dramsim.json",
        "counters.partial.json",
        "queues.partial.json",
        "raw_events.partial.csv",
        "simulator",
    }:
        raise ValueError("G10 terminal payload inventory mismatch")
    simulator = payload_root / "simulator"
    if {path.name for path in simulator.iterdir()} != {
        "inventory.json",
        "files",
    } or {path.name for path in (simulator / "files").iterdir()} != {
        "probe.log"
    }:
        raise ValueError("G10 terminal simulator inventory mismatch")
    if (simulator / "files/probe.log").read_bytes() != (
        b"PROBE_RUNTIME_FAILURE\n"
    ):
        raise ValueError("G10 terminal simulator log mismatch")
    expected_simulator_inventory = {
        "schema_version": "varp.g10.simulator-inventory.v1",
        "version": "probe.v1",
        "files": [
            {
                "path": "probe.log",
                "byte_count": 22,
                "sha256": sha256_file(simulator / "files/probe.log"),
                "role": "terminal log",
            }
        ],
    }
    if strict_json_bytes(
        (simulator / "inventory.json").read_bytes()
    ) != expected_simulator_inventory:
        raise ValueError("G10 terminal simulator manifest mismatch")
    expected_payload_json = {
        "error.json": {
            "schema_version": "varp.g10.error.v1",
            "error_code": "PROBE_RUNTIME_FAILURE",
        },
        "backend.json": {
            "schema_version": "varp.g10.backend.v1",
            "name": "probe",
        },
        "config.resolved.json": {
            "schema_version": "varp.g10.probe-config.v1",
            "fixture": True,
        },
        "rtl.json": {
            "schema_version": "varp.g10.rtl.v1",
            "applicable": False,
        },
        "dramsim.json": {
            "schema_version": "varp.g10.dram.v1",
            "applicable": False,
        },
        "counters.partial.json": {
            "schema_version": "varp.g10.partial-counters.v1",
            "raw_events": 1,
            "outstanding": 1,
            "adapter_identity": "probe.v1",
            "request_population": 1,
            "reorder_population": 0,
            "link_fifo_population": {
                "applicable": False,
                "reason": "probe backend has no link",
            },
            "link_credit_population": {
                "applicable": False,
                "reason": "probe backend has no link",
            },
            "dram_pending_population": {
                "applicable": False,
                "reason": "probe backend has no DRAM adapter",
            },
        },
        "queues.partial.json": {
            "schema_version": "varp.g10.partial-queues.v1",
            "request_queue": 1,
            "memory_queue": {
                "applicable": False,
                "reason": "probe backend has no memory queue",
            },
            "reorder_queue": 0,
            "outstanding_queue": 1,
        },
    }
    for name, expected in expected_payload_json.items():
        if strict_json_bytes((payload_root / name).read_bytes()) != expected:
            raise ValueError(f"G10 terminal payload mismatch: {name}")
    if (payload_root / "raw_events.partial.csv").read_bytes() != (
        b"event_index,event_type,reason\n"
        b"0,terminal,PROBE_RUNTIME_FAILURE\n"
    ):
        raise ValueError("G10 terminal raw event prefix mismatch")
    payload_digest = _json_digest(
        [
            {"path": relative, "sha256": sha256_file(payload_root / relative)}
            for relative in _all_regular_files(payload_root)
        ]
    )
    expected_artifact = {
        "schema_version": "varp.g10.artifact.v1",
        "status": "execution_failed",
        "payload": "failure",
        "payload_sha256": payload_digest,
        "inventory": _artifact_inventory(attempt),
    }
    record = strict_json_bytes((failure / "failure.json").read_bytes())
    if strict_json_bytes(
        (attempt / "artifact_manifest.json").read_bytes()
    ) != expected_artifact:
        raise ValueError("G10 terminal failure artifact binding mismatch")
    if record != {
        "schema_version": "varp.g10.failure-probe.v1",
        "attempt": "00000000",
        "physical_reservation": "00000000",
        "terminal_event": "PROBE_RUNTIME_FAILURE",
        "attempt_chain_digest": expected_failure_attempt["digest"],
        "failure_payload_digest": payload_digest,
    }:
        raise ValueError("G10 terminal failure probe mismatch")


def _worktree(commit: str, room: Path, root: Path = ROOT) -> Path:
    source = room / "source"
    if room.exists():
        shutil.rmtree(room)
    room.mkdir(parents=True)
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(source), commit],
        cwd=root,
        check=True,
    )
    return source


def _remove_worktree(source: Path, root: Path = ROOT) -> None:
    subprocess.run(
        ["git", "worktree", "remove", "--force", "--force", str(source)],
        cwd=root,
        check=False,
    )
    shutil.rmtree(source.parent, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=root, check=True)


def generate() -> Path:
    commit = require_clean_source(ROOT)
    source = _worktree(commit, ROOT / "build/g10-producer-room")
    try:
        output = Path("build/g10-produced/bundle")
        env = {**os.environ, "PYTHONPATH": str(source / "src"), "LC_ALL": "C"}
        subprocess.run(
            [
                sys.executable,
                "-m",
                "varp.g10",
                "produce",
                "--output",
                str(output),
                "--producer-commit",
                commit,
            ],
            cwd=source,
            env=env,
            check=True,
        )
        target = ROOT / EVIDENCE_RELATIVE
        if target.exists():
            raise ValueError("G10 evidence destination already exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.parent / f".{target.name}.staging"
        if staging.exists():
            raise ValueError("G10 evidence publication staging exists")
        shutil.copytree(source / output, staging)
        try:
            verify(staging.relative_to(ROOT), ROOT)
            for relative in _all_regular_files(staging):
                with (staging / relative).open("rb") as stream:
                    os.fsync(stream.fileno())
            for directory in sorted(
                (path for path in staging.rglob("*") if path.is_dir()),
                reverse=True,
            ):
                fsync_dir(directory)
            fsync_dir(staging)
            rename_absent(staging, target)
            fsync_dir(target.parent)
        except FileExistsError:
            raise
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    finally:
        _remove_worktree(source)
    return ROOT / EVIDENCE_RELATIVE


def validate(bundle: Path = EVIDENCE_RELATIVE) -> dict[str, Any]:
    bundle_path, _ = project_relative_path(ROOT, bundle, must_exist=True)
    source_manifest = strict_json_bytes(
        (bundle_path / "clean_source_manifest.json").read_bytes()
    )
    commit = source_manifest["producer_commit"]
    source = _worktree(commit, ROOT / "build/g10-validator-room")
    try:
        copied = source / "build/g10-input/bundle"
        copied.parent.mkdir(parents=True)
        shutil.copytree(bundle_path, copied)
        env = {**os.environ, "PYTHONPATH": str(source / "src"), "LC_ALL": "C"}
        process = subprocess.run(
            [
                sys.executable,
                "-m",
                "varp.g10",
                "verify",
                "--bundle",
                "build/g10-input/bundle",
            ],
            cwd=source,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if process.returncode:
            raise ValueError("detached G10 validation failed: " + process.stderr)
        result = strict_json_bytes(process.stdout.encode())
        rebuilt = source / "build/g10-rebuilt/bundle"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "varp.g10",
                "produce",
                "--output",
                "build/g10-rebuilt/bundle",
                "--producer-commit",
                commit,
            ],
            cwd=source,
            env=env,
            check=True,
            capture_output=True,
        )
        _compare_trees(copied, rebuilt)
        return result
    finally:
        _remove_worktree(source)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run")
    validate_parser = commands.add_parser("validate")
    validate_parser.add_argument("--bundle", type=Path, default=EVIDENCE_RELATIVE)
    produce_parser = commands.add_parser("produce")
    produce_parser.add_argument("--output", type=Path, required=True)
    produce_parser.add_argument("--producer-commit", required=True)
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--bundle", type=Path, required=True)
    expand_parser = commands.add_parser("expand")
    expand_parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            print(generate())
        elif args.command == "validate":
            print(json.dumps(validate(args.bundle), indent=2, sort_keys=True))
        elif args.command == "produce":
            print(produce(args.output, args.producer_commit))
        elif args.command == "verify":
            print(json.dumps(verify(args.bundle), sort_keys=True))
        else:
            _, cases = expand_cases(ROOT)
            result = {
                "levels": 56,
                "cells": 66,
                "children": len(cases),
                "invalid_config": sum(
                    row["status"] == "invalid_config" for row in cases
                ),
                "unsupported_backend": sum(
                    row["status"] == "unsupported_backend" for row in cases
                ),
            }
            print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"G10 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
