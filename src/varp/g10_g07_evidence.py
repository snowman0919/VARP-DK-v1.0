"""Materialize and independently validate G07 replay evidence for G10."""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any

from varp.g07_direct import packed_result as pack_direct
from varp.g07_direct import projection
from varp.g07_replay import packed_result as pack_replay
from varp.g07_replay import replay
from varp.g07_trace import (
    GEOMETRIES,
    build_trace,
    canonical_json,
    contract_sha256,
)
from varp.generated_contract import CONTRACT_SHA256, Request
from varp.workbench_support import strict_json_bytes


G07_FILES = {
    "request_trace.bin",
    "payload_tags.csv",
    "direct_result.bin",
    "replay_result.bin",
    "replay_report.json",
    "correctness.json",
}
DEMAND_COLUMNS = (
    "time_fs",
    "main_cycle",
    "epoch",
    "request_id",
    "sequence_id",
    "transport_ordinal",
    "address_bytes",
    "length_bytes",
    "tile_id",
    "stream_id",
    "burst_index",
    "burst_count",
    "operation",
    "traffic_class",
    "flags",
    "expected_data_tag",
)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _load_inputs(
    project_root: Path,
    evidence_root: Path,
) -> tuple[dict[str, Any], bytes, bytes]:
    backend = strict_json_bytes((evidence_root / "backend.json").read_bytes())
    workload = backend.get("workload")
    seed = backend.get("seed")
    if workload not in GEOMETRIES or seed not in (7, 19, 43):
        raise ValueError("G10 G07 backend workload or seed mismatch")
    records: list[bytes] = []
    tags: list[tuple[int, int]] = []
    with (evidence_root / "demand_ledger.csv").open(
        "r", encoding="utf-8", newline=""
    ) as stream:
        reader = csv.DictReader(stream, strict=True)
        if tuple(reader.fieldnames or ()) != DEMAND_COLUMNS:
            raise ValueError("G10 G07 demand ledger header mismatch")
        for expected_id, row in enumerate(reader):
            try:
                request = Request(
                    request_id=int(row["request_id"]),
                    sequence_id=int(row["sequence_id"]),
                    address_bytes=int(row["address_bytes"]),
                    length_bytes=int(row["length_bytes"]),
                    tile_id=int(row["tile_id"]),
                    stream_id=int(row["stream_id"]),
                    burst_index=int(row["burst_index"]),
                    burst_count=int(row["burst_count"]),
                    operation=int(row["operation"]),
                    traffic_class=int(row["traffic_class"]),
                    flags=int(row["flags"]),
                    reserved=0,
                )
                tag = int(row["expected_data_tag"])
            except (KeyError, ValueError) as error:
                raise ValueError("G10 G07 demand row mismatch") from error
            if (
                request.request_id != expected_id
                or int(row["epoch"]) != 1
                or int(row["transport_ordinal"]) != expected_id
                or not 0 <= tag < 1 << 64
            ):
                raise ValueError("G10 G07 demand order mismatch")
            records.append(request.pack() + tag.to_bytes(8, "little"))
            tags.append((request.request_id, tag))
    trace = b"".join(records)
    expected = build_trace(
        str(workload),
        "sequential",
        int(seed),
        contract_sha256(project_root),
    )
    if trace != expected.payload:
        raise ValueError("G10 demand trace differs from locked G07 trace")
    tag_payload = (
        "request_id,expected_data_tag\n"
        + "".join(f"{request_id},{tag}\n" for request_id, tag in tags)
    ).encode("ascii")
    return backend, trace, tag_payload


def _expected_artifacts(
    project_root: Path,
    evidence_root: Path,
) -> dict[str, bytes]:
    backend, trace, tag_payload = _load_inputs(
        project_root, evidence_root
    )
    workload = str(backend["workload"])
    seed = int(backend["seed"])
    k_size, n_size, _ = GEOMETRIES[workload]
    direct_payload = pack_direct(
        projection(
            workload,
            k=k_size,
            n=n_size,
            tile_n=4,
            request_bytes=128,
            seed=seed,
        )
    )
    replayed = replay(
        trace,
        workload=workload,
        k=k_size,
        n=n_size,
        tile_n=4,
        request_bytes=128,
        seed=seed,
    )
    replay_payload = pack_replay(replayed.values)
    if direct_payload != replay_payload:
        raise ValueError("G10 G07 direct and replay results differ")
    direct_sha = _sha256(direct_payload)
    replay_sha = _sha256(replay_payload)
    trace_sha = _sha256(trace)
    replay_report = canonical_json(
        {
            "schema_version": "varp.g10.g07-replay-report.v1",
            "workload": workload,
            "seed": seed,
            "records": replayed.records,
            "unique_records": replayed.unique_records,
            "contributed_bytes": replayed.contributed_bytes,
            "tagged_bytes": replayed.tagged_bytes,
            "trace_sha256": trace_sha,
            "direct_result_sha256": direct_sha,
            "replay_result_sha256": replay_sha,
        }
    )
    correctness = canonical_json(
        {
            "schema_version": "varp.g10.g07-correctness.v1",
            "workload": workload,
            "seed": seed,
            "request_contract_sha256": CONTRACT_SHA256,
            "g07_contract_sha256": contract_sha256(project_root),
            "demand_requests": replayed.records,
            "trace_sha256": trace_sha,
            "direct_result_sha256": direct_sha,
            "replay_result_sha256": replay_sha,
            "direct_equals_replay": True,
            "valid": True,
        }
    )
    return {
        "request_trace.bin": trace,
        "payload_tags.csv": tag_payload,
        "direct_result.bin": direct_payload,
        "replay_result.bin": replay_payload,
        "replay_report.json": replay_report,
        "correctness.json": correctness,
    }


def materialize_g07_evidence(
    project_root: Path,
    evidence_root: Path,
) -> dict[str, Any]:
    """Create the closed G07 subtree from one completed G10 child."""

    expected = _expected_artifacts(project_root, evidence_root)
    target = evidence_root / "g07"
    if target.exists():
        raise ValueError("G10 G07 evidence subtree already exists")
    target.mkdir()
    for name, payload in expected.items():
        (target / name).write_bytes(payload)
    return validate_g07_evidence(project_root, evidence_root)


def validate_g07_evidence(
    project_root: Path,
    evidence_root: Path,
) -> dict[str, Any]:
    """Byte-validate a G10 child's closed G07 replay subtree."""

    expected = _expected_artifacts(project_root, evidence_root)
    target = evidence_root / "g07"
    if (
        not target.is_dir()
        or {path.name for path in target.iterdir() if path.is_file()}
        != G07_FILES
        or any(path.is_dir() for path in target.iterdir())
    ):
        raise ValueError("G10 G07 evidence inventory mismatch")
    for name, payload in expected.items():
        if (target / name).read_bytes() != payload:
            raise ValueError(f"G10 G07 evidence differs: {name}")
    report = strict_json_bytes(expected["replay_report.json"])
    return {
        "schema_version": "varp.g10.g07-evidence-validation.v1",
        "workload": report["workload"],
        "seed": report["seed"],
        "records": report["records"],
        "trace_sha256": report["trace_sha256"],
        "result_sha256": report["replay_result_sha256"],
        "valid": True,
    }
