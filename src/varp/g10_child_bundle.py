"""Atomic materialization and closed validation of one full G10 child."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path
import shutil
import tempfile
from typing import Any, Iterable

from varp.g10_child_metrics import derive_child_metrics
from varp.g10_execution import (
    build_config_consumption,
    validate_config_consumption,
)
from varp.g10_metrics import load_and_validate
from varp.g10_raw_evidence import validate_raw_evidence_for_case
from varp.workbench_support import (
    canonical_json,
    rename_absent,
    strict_json_bytes,
)


SCHEMA_VERSION = "varp.g10.full-child-validation.v1"
SIMULATOR_VERSION = "varp.g10.simulator-inventory.v1"
METRIC_COLUMNS = (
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
)
TOP_LEVEL_FILES = {
    "backend.json",
    "config.resolved.json",
    "config_consumption.json",
    "correctness.json",
    "counters.json",
    "metrics.csv",
    "warmup_events.csv",
    "demand_ledger.csv",
    "burst_events.csv",
    "mapping_events.csv",
    "queue_events.csv",
    "prefetch_events.csv",
    "link_events.csv",
    "dram_events.csv",
    "response_events.csv",
    "consumer_events.csv",
    "clock_events.csv",
    "rtl.json",
    "dramsim.json",
}
TOP_LEVEL_DIRECTORIES = {"g07", "simulator"}
PRODUCTION_LEDGERS = {
    name
    for name in TOP_LEVEL_FILES
    if name.endswith("_events.csv") or name == "demand_ledger.csv"
}
AUXILIARY_LEDGERS = {
    "occupancy_events.csv",
    "queue_warmup_events.csv",
    "prefetch_warmup_events.csv",
    "link_warmup_events.csv",
}
REQUIRED_SINGLETON_ROLES = {
    "generated_verilog",
    "executable_provenance",
    "library_provenance",
    "selected_ini",
    "derived_ini",
    "dram_final_json",
    "dram_final_text",
    "stdout_normalized",
    "stderr_normalized",
}
ALLOWED_ROLES = REQUIRED_SINGLETON_ROLES | {
    "command_trace",
    "factor_probe_waveform",
    "raw_validation_ledger",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _metric_bytes(rows: list[dict[str, Any]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=METRIC_COLUMNS,
        lineterminator="\n",
        extrasaction="raise",
    )
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                name: (
                    ""
                    if row[name] is None
                    else "true"
                    if row[name] is True
                    else "false"
                    if row[name] is False
                    else row[name]
                )
                for name in METRIC_COLUMNS
            }
        )
    return stream.getvalue().encode("utf-8")


def _simulator_entries(
    simulator: Path,
    *,
    channels: int,
) -> list[dict[str, Any]]:
    inventory = strict_json_bytes((simulator / "inventory.json").read_bytes())
    if (
        not isinstance(inventory, dict)
        or set(inventory) != {"schema_version", "files"}
        or inventory["schema_version"] != SIMULATOR_VERSION
        or not isinstance(inventory["files"], list)
    ):
        raise ValueError("G10 simulator inventory header mismatch")
    files_root = simulator / "files"
    if not files_root.is_dir():
        raise ValueError("G10 simulator files directory is missing")
    actual = {
        path.relative_to(files_root).as_posix()
        for path in files_root.rglob("*")
        if path.is_file()
    }
    if any(path.is_symlink() for path in simulator.rglob("*")):
        raise ValueError("G10 simulator inventory contains a symlink")
    expected: set[str] = set()
    role_counts: dict[str, int] = {}
    previous = ""
    for entry in inventory["files"]:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"path", "byte_count", "sha256", "role"}
            or not isinstance(entry["path"], str)
            or not entry["path"]
            or entry["path"].startswith("/")
            or ".." in Path(entry["path"]).parts
            or entry["path"] <= previous
            or entry["role"] not in ALLOWED_ROLES
        ):
            raise ValueError("G10 simulator inventory entry mismatch")
        path = files_root / entry["path"]
        if (
            not path.is_file()
            or entry["byte_count"] != path.stat().st_size
            or entry["sha256"] != _sha256(path)
        ):
            raise ValueError("G10 simulator inventory digest mismatch")
        previous = entry["path"]
        expected.add(entry["path"])
        role_counts[entry["role"]] = role_counts.get(entry["role"], 0) + 1
    if expected != actual:
        raise ValueError("G10 simulator file inventory is not closed")
    if any(role_counts.get(role) != 1 for role in REQUIRED_SINGLETON_ROLES):
        raise ValueError("G10 simulator singleton role inventory mismatch")
    if role_counts.get("command_trace") != channels:
        raise ValueError("G10 simulator command trace cardinality mismatch")
    if role_counts.get("raw_validation_ledger") != len(AUXILIARY_LEDGERS):
        raise ValueError("G10 simulator raw ledger cardinality mismatch")
    return inventory["files"]


def _derived_json(
    report: dict[str, Any],
    execution_case: dict[str, Any],
    simulator_entries: list[dict[str, Any]],
) -> dict[str, bytes]:
    factor = report.get("factor_proof")
    g07 = report.get("g07_replay")
    route = report.get("route_proof")
    if (
        not isinstance(factor, dict)
        or factor.get("valid") is not True
        or not isinstance(g07, dict)
        or g07.get("valid") is not True
        or not isinstance(route, dict)
        or route.get("valid") is not True
    ):
        raise ValueError(
            "G10 full child lacks valid factor, route, or G07 proof"
        )
    by_role = {
        role: [entry for entry in simulator_entries if entry["role"] == role]
        for role in ALLOWED_ROLES
    }
    return {
        "correctness.json": canonical_json(
            {
                "schema_version": "varp.g10.full-correctness.v1",
                "execution_case_id": execution_case["execution_case_id"],
                "status": "succeeded_full",
                "raw_evidence_valid": True,
                "factor_proof": factor,
                "route_proof": route,
                "g07_replay": g07,
                "valid": True,
            }
        ),
        "counters.json": canonical_json(
            {
                "schema_version": "varp.g10.full-counters.v1",
                "execution_case_id": execution_case["execution_case_id"],
                "counters": report["metric_counters"],
            }
        ),
        "rtl.json": canonical_json(
            {
                "schema_version": "varp.g10.rtl-provenance.v1",
                "elaboration_key_sha256": execution_case[
                    "backend_elaboration_key_sha256"
                ],
                "generated_verilog_sha256": by_role[
                    "generated_verilog"
                ][0]["sha256"],
            }
        ),
        "dramsim.json": canonical_json(
            {
                "schema_version": "varp.g10.dramsim-provenance.v1",
                "channels": report["channels"],
                "profile_sha256": report["normalized_profile_sha256"],
                "final_json_sha256": by_role["dram_final_json"][0]["sha256"],
                "final_text_sha256": by_role["dram_final_text"][0]["sha256"],
            }
        ),
    }


def _write_inventory(
    simulator: Path,
    artifacts: Iterable[tuple[str, Path, str]],
) -> None:
    files_root = simulator / "files"
    files_root.mkdir(parents=True)
    seen: set[str] = set()
    entries = []
    for relative, source, role in sorted(artifacts, key=lambda row: row[0]):
        path = Path(relative)
        if (
            path.is_absolute()
            or ".." in path.parts
            or path.as_posix() in seen
            or role not in ALLOWED_ROLES
            or not source.is_file()
        ):
            raise ValueError("invalid G10 simulator artifact")
        seen.add(path.as_posix())
        target = files_root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        entries.append(
            {
                "path": path.as_posix(),
                "byte_count": target.stat().st_size,
                "sha256": _sha256(target),
                "role": role,
            }
        )
    (simulator / "inventory.json").write_bytes(
        canonical_json(
            {"schema_version": SIMULATOR_VERSION, "files": entries}
        )
    )


def validate_full_child(
    project_root: Path,
    full_root: Path,
    execution_case: dict[str, Any],
) -> dict[str, Any]:
    """Independently validate one exact, closed ``succeeded_full`` tree."""

    if (
        not full_root.is_dir()
        or {path.name for path in full_root.iterdir() if path.is_file()}
        != TOP_LEVEL_FILES
        or {path.name for path in full_root.iterdir() if path.is_dir()}
        != TOP_LEVEL_DIRECTORIES
        or any(path.is_symlink() for path in full_root.rglob("*"))
    ):
        raise ValueError("G10 full-child top-level inventory mismatch")
    simulator_entries = _simulator_entries(
        full_root / "simulator",
        channels=execution_case["resolved_execution_config"]["experiment"][
            "memory"
        ]["channels"],
    )
    config = strict_json_bytes(
        (full_root / "config.resolved.json").read_bytes()
    )
    if config != execution_case["resolved_execution_config"]:
        raise ValueError("G10 full-child resolved config mismatch")
    consumption = strict_json_bytes(
        (full_root / "config_consumption.json").read_bytes()
    )
    validate_config_consumption(execution_case, consumption)
    report = validate_raw_evidence_for_case(
        project_root, full_root, execution_case
    )
    rows = derive_child_metrics(project_root, full_root, execution_case)
    registry = load_and_validate(project_root)
    expected_names = {
        *registry["inherited"]["definitions"],
        *registry["additions"]["definitions"],
    }
    if {row["metric_name"] for row in rows} != expected_names:
        raise ValueError("G10 full-child metric-name inventory mismatch")
    if (full_root / "metrics.csv").read_bytes() != _metric_bytes(rows):
        raise ValueError("G10 full-child metric table mismatch")
    expected_json = _derived_json(report, execution_case, simulator_entries)
    for name, payload in expected_json.items():
        if (full_root / name).read_bytes() != payload:
            raise ValueError(f"G10 full-child derived artifact mismatch: {name}")
    return {
        "schema_version": SCHEMA_VERSION,
        "execution_case_id": execution_case["execution_case_id"],
        "status": "succeeded_full",
        "metric_names": len({row["metric_name"] for row in rows}),
        "metric_rows": len(rows),
        "payload_files": sum(
            path.is_file() for path in full_root.rglob("*")
        ),
        "valid": True,
    }


def materialize_full_child(
    project_root: Path,
    staging_root: Path,
    full_root: Path,
    execution_case: dict[str, Any],
    simulator_artifacts: Iterable[tuple[str, Path, str]],
) -> dict[str, Any]:
    """Publish one full child by absent-target atomic rename."""

    if full_root.exists():
        raise ValueError("G10 full-child destination already exists")
    report = validate_raw_evidence_for_case(
        project_root, staging_root, execution_case
    )
    rows = derive_child_metrics(project_root, staging_root, execution_case)
    full_root.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(
        tempfile.mkdtemp(prefix=f".{full_root.name}.", dir=full_root.parent)
    )
    try:
        for name in PRODUCTION_LEDGERS | {"backend.json"}:
            shutil.copyfile(staging_root / name, temporary / name)
        shutil.copytree(staging_root / "g07", temporary / "g07")
        archived = [
            (
                f"raw/{name}",
                staging_root / name,
                "raw_validation_ledger",
            )
            for name in AUXILIARY_LEDGERS
        ]
        _write_inventory(
            temporary / "simulator",
            [*simulator_artifacts, *archived],
        )
        simulator_entries = _simulator_entries(
            temporary / "simulator", channels=report["channels"]
        )
        (temporary / "config.resolved.json").write_bytes(
            canonical_json(execution_case["resolved_execution_config"])
        )
        (temporary / "config_consumption.json").write_bytes(
            canonical_json(build_config_consumption(execution_case))
        )
        (temporary / "metrics.csv").write_bytes(_metric_bytes(rows))
        for name, payload in _derived_json(
            report, execution_case, simulator_entries
        ).items():
            (temporary / name).write_bytes(payload)
        validation = validate_full_child(
            project_root, temporary, execution_case
        )
        rename_absent(temporary, full_root)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return validation
