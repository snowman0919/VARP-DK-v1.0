"""G07 workload/reference evidence production and validation."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from typing import Any

from varp.g01 import extract_clean_source, git
from varp.g07_direct import packed_result as pack_direct
from varp.g07_direct import projection
from varp.g07_replay import packed_result as pack_replay
from varp.g07_replay import replay
from varp.g07_trace import (
    CONTRACT_VERSION,
    GEOMETRIES,
    ORDERS,
    TraceArtifact,
    build_trace,
    canonical_json,
    contract_sha256,
    permutation,
    sha256_bytes,
    splitmix_values,
    stress_summary,
)


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUN_ID = "g07-workload-reference"
PRIMARY_SEED = 7
ALTERNATE_SEED = 19
REQUEST_CONTRACT_VERSION = "2.0.0"
REQUEST_CONTRACT_SHA256 = (
    "7c9fcf3f32c210d8610d290f5121b7686378a8fe00ce66638f5081c46ebcdd05"
)
SOURCE_ROOTS = (
    "configs",
    "docs/claim_audits",
    "docs/decisions",
    "docs/stage_reports",
    "hw/src",
    "native",
    "plugins",
    "project",
    "schemas",
    "scripts",
    "src",
    "tests",
)
SOURCE_FILES = (
    "CMakeLists.txt",
    "Makefile",
    "architecture.md",
    "build.sbt",
    "pyproject.toml",
)
TRACE_FIELDS = {
    "schema_version",
    "artifact_kind",
    "g07_contract_version",
    "g07_contract_sha256",
    "request_contract_version",
    "request_contract_sha256",
    "workload_plugin_api_version",
    "workload_plugin_implementation_version",
    "workload",
    "k",
    "n",
    "tile_k",
    "tile_n",
    "request_bytes",
    "record_size",
    "tile_count",
    "chunks_per_tile",
    "request_count",
    "seed_hex",
    "effective_data_seed",
    "order",
    "byte_count",
    "sha256",
    "order_sha256",
}
RESULT_FIELDS = {
    "schema_version",
    "artifact_kind",
    "g07_contract_version",
    "g07_contract_sha256",
    "request_contract_version",
    "request_contract_sha256",
    "workload_plugin_api_version",
    "workload_plugin_implementation_version",
    "workload",
    "k",
    "n",
    "tile_k",
    "tile_n",
    "request_bytes",
    "result_element_bytes",
    "result_count",
    "seed_hex",
    "effective_data_seed",
    "order",
    "byte_count",
    "sha256",
    "direct_sha256",
    "replay_sha256",
    "samples",
    "minimum",
    "maximum",
    "sum",
}
REQUEST_KATS = {
    "attention": (
        "0000000000000000000000000000000080000000000000000000000020000000",
        "ff230000ff23000080ff110000000000800000001f01000000001f0020001000",
    ),
    "lm_head": (
        "0000000000000000000000000000000080000000000000000000000024000000",
        "ff8f0000ff8f000080ff47000000000080000000ff0300000000230024001000",
    ),
    "mlp": (
        "0000000000000000000000000000000080000000000000000000000024000000",
        "fff20000fff20000807f79000000000080000000bf0600000000230024001000",
    ),
}
COUNT_KATS = {
    "attention": (288, 32, 9216, 368640, 4608),
    "lm_head": (1024, 36, 36864, 1474560, 16384),
    "mlp": (1728, 36, 62208, 2488320, 27648),
}
KATS = {
    7: {
        "attention": {
            "traces": (
                "d71eb02cbc96ef689cd32bc13775522b18b6a52573449731ad3cbd68691d7cd3",
                "8c2f29e99b88bab8de8422c4dffdcc2fd397b727cdc9d4843d2acedfafca9715",
            ),
            "orders": (
                "c97eaee0ceb2aae4ee049214d6045db0566dfde376d1608a4135c36b83b672ed",
                "1b05f47b0b9e34d41ddd4db80292ec0d120e058746f1dc4c373f66066a3646d9",
            ),
            "result": "99e462f0c303754352766c419feb5129d826f273070ad0ebb00a56db30de304b",
            "samples": [582656, 582656, 582656, 582656, 582656],
            "aggregates": (582656, 582656, 671219712),
            "splitmix": (
                "f8929f6953366fb2",
                "becbe4b5385f9a39",
                "843039173987fbd1",
                "616b2c0e60e79343",
            ),
            "perm10": (3, 7, 0, 5, 2, 8, 9, 1, 6, 4),
            "stress": (0, 27962664, 9125, 4707, 1161600),
        },
        "lm_head": {
            "traces": (
                "630ad3fdef1b84bd7bf1b4afbf61667011a6cc5dd6cfd4f033f7b1886795bf44",
                "9943d683156dcf61471476a0e154d25afd23597181981c5607c69bd1d3c70e11",
            ),
            "orders": (
                "c423fd383a6240c90a1e5e4c83c6000043913b355923e66b026d10758e148864",
                "ff779d6f179463a4ea22ba808fd00f421af476c4ed5201c08b3909a8ecde1495",
            ),
            "result": "ffe39333c22662607d80b7ebafc34dcdc47c4440d88d9b2de1d3e6c5eba37eb4",
            "samples": [598400, -881792, 598400, 598400, -881792],
            "aggregates": (-881792, 598400, -580386816),
            "splitmix": (
                "3a015feb3bc09958",
                "c09098cf09920e3c",
                "f9ea8f3390a85400",
                "3c799d33fd6ffc37",
            ),
            "perm10": (9, 5, 7, 1, 3, 4, 2, 8, 0, 6),
            "stress": (2, 454431656, 36753, 18400, 4681728),
        },
        "mlp": {
            "traces": (
                "58f562dea3f46e45cd5fcb4c3217f6326e20e09a3a3aa03989ee5a15ea745b12",
                "394ab4d75d35fc1bbf463e94a8abcac2afd6a66a7c5c5a41d65e52dd5f01c77d",
            ),
            "orders": (
                "78dfa488e3c652c389e71a853195f3b98a041ff22d0aa23c5b1d0543f54aace3",
                "dfa92b5ff1ec9de3cbe8b135a772988a91b5cd7584eda13ae0a0b2f0eb84c343",
            ),
            "result": "04d327375c7aea6ba0c0880fdad318764bbc922b4abd1db9617c3108665eba49",
            "samples": [598400, -881792, 598400, 598400, -881792],
            "aggregates": (-881792, 598400, -979402752),
            "splitmix": (
                "d84c62e990759094",
                "1b17551c738c504f",
                "f0751485a6c19810",
                "f12c8574d2c4dd3d",
            ),
            "perm10": (8, 4, 7, 9, 3, 5, 2, 0, 1, 6),
            "stress": (2, 1292739970, 62013, 31139, 7938816),
        },
    },
    19: {
        "attention": {
            "traces": (
                "750ccbd7ac8e0be7c23c46a61f6102f88d8355e9bdbd15432034f4a53651620e",
                "be1a485c5707100756521d7fdc589dc524a7683af0b157a83d3a01ff1b112f46",
            ),
            "orders": (
                "c97eaee0ceb2aae4ee049214d6045db0566dfde376d1608a4135c36b83b672ed",
                "aa7210fb0241722a290656b9eae2e014e3b96c7eba11a85d9a3ffd9568582aa9",
            ),
            "result": "bb23954c895e10d62e1f539c6d9aac8422c12a35e970a6c101adfcbead88a7f6",
            "samples": [1238016, 1238016, 1238016, 1238016, 1238016],
            "aggregates": (1238016, 1238016, 1426194432),
            "splitmix": (
                "89405a746488a545",
                "0f125d86b1d7f861",
                "6586880b9affdf68",
                "a09c6a51240f2464",
            ),
            "perm10": (6, 9, 3, 5, 1, 2, 8, 0, 4, 7),
            "stress": (2, 28246986, 9183, 4604, 1172224),
        },
        "lm_head": {
            "traces": (
                "6eaf18c3aa090970085dc211620f8f0fbdd4a4ad5f21a5e0906d5e7d229f351d",
                "d8fda893cbd5ead036a48de4bc0e09369f5f389753c1112dd710764c9f925ec2",
            ),
            "orders": (
                "c423fd383a6240c90a1e5e4c83c6000043913b355923e66b026d10758e148864",
                "324e10962591ca45e20804cbd739784d8dadd0c1552e6c6c119287559faa9262",
            ),
            "result": "662b0dab7c8197d87600f3029f79c0900ce0fa2c49e0abbd857fe7bfb25b86f1",
            "samples": [1466496, -966528, 1466496, 1466496, -966528],
            "aggregates": (-966528, 1466496, 1023934464),
            "splitmix": (
                "fb37fb2eeb88da4b",
                "21c59359d2f7f3ea",
                "4cf88c44cccf7808",
                "d61c6474111ba3a2",
            ),
            "perm10": (2, 6, 9, 5, 1, 3, 4, 0, 8, 7),
            "stress": (0, 453013888, 36787, 18480, 4691584),
        },
        "mlp": {
            "traces": (
                "c27de77896ae1ea03977d2f8ffe2c8f7ffeae998ff55ed1fc63768791a2e194d",
                "deb8460126611dddf33b7abbfdd2a539594bffff68089bd2217913b5cc75ad09",
            ),
            "orders": (
                "78dfa488e3c652c389e71a853195f3b98a041ff22d0aa23c5b1d0543f54aace3",
                "40c9412d6cc8c878cc0f61216852799ce42e3d0f316b39ee988e960cee52f8d5",
            ),
            "result": "fd35fb93341a205152382cb3204a6bbb507fd2307d75d2dfb9d56ea11889f637",
            "samples": [1466496, -966528, 1466496, 1466496, -966528],
            "aggregates": (-966528, 1466496, 1727889408),
            "splitmix": (
                "a3261daaab9ce1f7",
                "b0f370089f42391f",
                "cc93225c4077f6c7",
                "62b2884db7e9991c",
            ),
            "perm10": (1, 0, 2, 4, 8, 5, 3, 7, 6, 9),
            "stress": (0, 1292823634, 62021, 31129, 7939072),
        },
    },
}
TAG_KATS = {
    7: ("ce60e940c1b31da5", "482023f55674e1a5"),
    19: ("1362f091a1f09ea5", "c929b04803c954a5"),
}


def _safe_run_id(run_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError("run-id may contain only letters, digits, - and _")
    return run_id


def _source_inputs(root: Path) -> tuple[str, ...]:
    paths = set(SOURCE_FILES)
    for relative in SOURCE_ROOTS:
        source = root / relative
        if not source.is_dir():
            raise ValueError(f"G07 source root is missing: {relative}")
        paths.update(
            str(path.relative_to(root))
            for path in source.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix != ".pyc"
        )
    missing = [relative for relative in paths if not (root / relative).is_file()]
    if missing:
        raise ValueError("G07 source input is missing")
    return tuple(sorted(paths))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_canonical(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical_json(payload))


def _read_canonical(path: Path) -> Any:
    payload = path.read_bytes()
    value = json.loads(payload)
    if canonical_json(value) != payload:
        raise ValueError(f"noncanonical JSON: {path}")
    return value


def _validate_plugin_manifests(root: Path) -> None:
    entrypoints = {
        "attention": (
            "varp.plugins.workload:AttentionWorkload",
            "varp.plugins.AttentionWorkloadProvider",
        ),
        "lm_head": (
            "varp.plugins.workload:LmHeadWorkload",
            "varp.plugins.LmHeadWorkloadProvider",
        ),
        "mlp": (
            "varp.plugins.workload:MlpWorkload",
            "varp.plugins.MlpWorkloadProvider",
        ),
    }
    for workload, (entrypoint, scala_key) in entrypoints.items():
        manifest = json.loads(
            (
                root
                / "plugins"
                / "workload"
                / workload
                / "manifest.json"
            ).read_text(encoding="utf-8")
        )
        if (
            set(manifest)
            != {
                "kind",
                "name",
                "api_version",
                "implementation_version",
                "contract_major",
                "deterministic",
                "capabilities",
                "parameter_schema",
                "defaults",
                "python_entrypoint",
                "scala_key",
            }
            or manifest["kind"] != "workload"
            or manifest["name"] != workload
            or manifest["api_version"] != "1.0.0"
            or manifest["implementation_version"] != "1.0.0"
            or manifest["contract_major"] != 1
            or manifest["deterministic"] is not True
            or manifest["python_entrypoint"] != entrypoint
            or manifest["scala_key"] != scala_key
            or set(manifest["capabilities"])
            != {"python_reference", "scala_simulation", "golden_trace"}
            or manifest["parameter_schema"]
            != {
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            }
            or manifest["defaults"] != {}
        ):
            raise ValueError(
                f"G07 workload plugin identity mismatch: {workload}"
            )


def _result_manifest(
    trace: TraceArtifact,
    values: tuple[int, ...],
    direct_payload: bytes,
    replay_payload: bytes,
) -> dict[str, Any]:
    if direct_payload != replay_payload:
        raise ValueError("direct and replay result bytes disagree")
    trace_manifest = trace.manifest
    n_size = trace_manifest["n"]
    indices = [0, 1, n_size // 2, n_size - 2, n_size - 1]
    digest = sha256_bytes(direct_payload)
    return {
        "schema_version": "varp.g07.result.v1",
        "artifact_kind": "result",
        "g07_contract_version": trace_manifest[
            "g07_contract_version"
        ],
        "g07_contract_sha256": trace_manifest[
            "g07_contract_sha256"
        ],
        "request_contract_version": trace_manifest[
            "request_contract_version"
        ],
        "request_contract_sha256": trace_manifest[
            "request_contract_sha256"
        ],
        "workload_plugin_api_version": trace_manifest[
            "workload_plugin_api_version"
        ],
        "workload_plugin_implementation_version": trace_manifest[
            "workload_plugin_implementation_version"
        ],
        "workload": trace_manifest["workload"],
        "k": trace_manifest["k"],
        "n": n_size,
        "tile_k": trace_manifest["tile_k"],
        "tile_n": trace_manifest["tile_n"],
        "request_bytes": trace_manifest["request_bytes"],
        "result_element_bytes": 4,
        "result_count": len(values),
        "seed_hex": trace_manifest["seed_hex"],
        "effective_data_seed": trace_manifest["effective_data_seed"],
        "order": trace_manifest["order"],
        "byte_count": len(direct_payload),
        "sha256": digest,
        "direct_sha256": digest,
        "replay_sha256": sha256_bytes(replay_payload),
        "samples": [
            {"index": index, "value": values[index]}
            for index in indices
        ],
        "minimum": min(values),
        "maximum": max(values),
        "sum": sum(values),
    }


def snapshot(destination: Path, seed: int) -> None:
    if destination.exists():
        raise ValueError("snapshot destination already exists")
    _validate_plugin_manifests(ROOT)
    contract_digest = contract_sha256(ROOT)
    events: list[dict[str, Any]] = []
    for workload, (k_size, n_size, _) in GEOMETRIES.items():
        events.append(
            {
                "stage": "direct",
                "workload": workload,
                "status": "start",
            }
        )
        direct_values = projection(
            workload,
            k=k_size,
            n=n_size,
            tile_n=4,
            request_bytes=128,
            seed=seed,
        )
        direct_payload = pack_direct(direct_values)
        events.append(
            {
                "stage": "direct",
                "workload": workload,
                "status": "pass",
                "result_sha256": sha256_bytes(direct_payload),
            }
        )
        for order in ORDERS:
            events.append(
                {
                    "stage": "replay",
                    "workload": workload,
                    "order": order,
                    "status": "start",
                }
            )
            trace = build_trace(
                workload, order, seed, contract_digest
            )
            replay_result = replay(
                trace.payload,
                workload=workload,
                k=k_size,
                n=n_size,
                tile_n=4,
                request_bytes=128,
                seed=seed,
            )
            replay_payload = pack_replay(replay_result.values)
            manifest = _result_manifest(
                trace,
                direct_values,
                direct_payload,
                replay_payload,
            )
            artifact_dir = destination / "artifacts" / workload
            manifest_dir = destination / "manifests" / workload
            artifact_dir.mkdir(parents=True, exist_ok=True)
            manifest_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / f"{order}.trace.bin").write_bytes(
                trace.payload
            )
            (artifact_dir / f"{order}.result.bin").write_bytes(
                direct_payload
            )
            _write_canonical(
                manifest_dir / f"{order}.trace.json",
                trace.manifest,
            )
            _write_canonical(
                manifest_dir / f"{order}.result.json", manifest
            )
            events.append(
                {
                    "stage": "replay",
                    "workload": workload,
                    "order": order,
                    "status": "pass",
                    "input_trace_sha256": trace.manifest["sha256"],
                    "result_sha256": manifest["replay_sha256"],
                    "records": replay_result.records,
                    "unique_records": replay_result.unique_records,
                    "contributed_bytes": replay_result.contributed_bytes,
                    "tagged_bytes": replay_result.tagged_bytes,
                }
            )
    (destination / "_stages.jsonl").write_bytes(
        b"".join(canonical_json(event) for event in events)
    )
    _validate_artifact_manifests(destination, seed, ROOT)
    _validate_normative_kats(destination, seed)
    _validate_padding_kat()


def _file_map(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): _sha256(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _subprocess_snapshot(
    destination: Path, seed: int, source_root: Path = ROOT
) -> None:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(source_root / "src")
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "varp.g07",
            "snapshot",
            "--output",
            str(destination),
            "--seed",
            str(seed),
        ],
        cwd=source_root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            "G07 isolated snapshot failed: "
            + completed.stderr.strip()
        )


def _decode_trace_order(payload: bytes) -> tuple[tuple[int, ...], tuple[int, ...]]:
    if len(payload) % 40:
        raise ValueError("invalid retained trace size")
    ids: list[int] = []
    addresses: list[int] = []
    for start in range(0, len(payload), 40):
        bits = int.from_bytes(payload[start : start + 32], "little")
        ids.append(bits & 0xFFFFFFFF)
        addresses.append((bits >> 64) & ((1 << 64) - 1))
    return tuple(ids), tuple(addresses)


def _stress_from_payload(
    payload: bytes, manifest: dict[str, Any]
) -> dict[str, Any]:
    request_ids, addresses = _decode_trace_order(payload)
    artifact = TraceArtifact(
        payload=payload,
        request_ids=request_ids,
        addresses=addresses,
        manifest=manifest,
    )
    return stress_summary(artifact)


def _expected_trace_manifest(
    payload: bytes,
    *,
    source_root: Path,
    workload: str,
    order: str,
    seed: int,
) -> dict[str, Any]:
    k_size, n_size, _ = GEOMETRIES[workload]
    request_ids, _ = _decode_trace_order(payload)
    order_digest = hashlib.sha256(
        b"".join(
            struct.pack("<I", request_id)
            for request_id in request_ids
        )
    ).hexdigest()
    return {
        "schema_version": "varp.g07.trace.v1",
        "artifact_kind": "trace",
        "g07_contract_version": CONTRACT_VERSION,
        "g07_contract_sha256": contract_sha256(source_root),
        "request_contract_version": REQUEST_CONTRACT_VERSION,
        "request_contract_sha256": REQUEST_CONTRACT_SHA256,
        "workload_plugin_api_version": "1.0.0",
        "workload_plugin_implementation_version": "1.0.0",
        "workload": workload,
        "k": k_size,
        "n": n_size,
        "tile_k": 16,
        "tile_n": 4,
        "request_bytes": 128,
        "record_size": 40,
        "tile_count": n_size // 4,
        "chunks_per_tile": (k_size * 4) // 128,
        "request_count": len(request_ids),
        "seed_hex": f"{seed:016x}",
        "effective_data_seed": seed & 0xFF,
        "order": order,
        "byte_count": len(payload),
        "sha256": sha256_bytes(payload),
        "order_sha256": order_digest,
    }


def _expected_result_manifest(
    payload: bytes,
    trace: dict[str, Any],
) -> dict[str, Any]:
    if len(payload) % 4:
        raise ValueError("G07 result payload is not signed INT32")
    values = struct.unpack(f"<{len(payload) // 4}i", payload)
    n_size = trace["n"]
    if len(values) != n_size:
        raise ValueError("G07 result count differs from geometry")
    indices = [0, 1, n_size // 2, n_size - 2, n_size - 1]
    digest = sha256_bytes(payload)
    return {
        "schema_version": "varp.g07.result.v1",
        "artifact_kind": "result",
        "g07_contract_version": trace["g07_contract_version"],
        "g07_contract_sha256": trace["g07_contract_sha256"],
        "request_contract_version": trace["request_contract_version"],
        "request_contract_sha256": trace["request_contract_sha256"],
        "workload_plugin_api_version": trace[
            "workload_plugin_api_version"
        ],
        "workload_plugin_implementation_version": trace[
            "workload_plugin_implementation_version"
        ],
        "workload": trace["workload"],
        "k": trace["k"],
        "n": n_size,
        "tile_k": 16,
        "tile_n": 4,
        "request_bytes": 128,
        "result_element_bytes": 4,
        "result_count": len(values),
        "seed_hex": trace["seed_hex"],
        "effective_data_seed": trace["effective_data_seed"],
        "order": trace["order"],
        "byte_count": len(payload),
        "sha256": digest,
        "direct_sha256": digest,
        "replay_sha256": digest,
        "samples": [
            {"index": index, "value": values[index]}
            for index in indices
        ],
        "minimum": min(values),
        "maximum": max(values),
        "sum": sum(values),
    }


def _validate_artifact_manifests(
    snapshot_root: Path, seed: int, source_root: Path
) -> None:
    for workload in GEOMETRIES:
        for order in ORDERS:
            trace_payload = (
                snapshot_root
                / "artifacts"
                / workload
                / f"{order}.trace.bin"
            ).read_bytes()
            result_payload = (
                snapshot_root
                / "artifacts"
                / workload
                / f"{order}.result.bin"
            ).read_bytes()
            expected_trace = _expected_trace_manifest(
                trace_payload,
                source_root=source_root,
                workload=workload,
                order=order,
                seed=seed,
            )
            observed_trace = _read_canonical(
                snapshot_root
                / "manifests"
                / workload
                / f"{order}.trace.json"
            )
            if observed_trace != expected_trace:
                raise ValueError(
                    f"G07 trace manifest meaning mismatch: "
                    f"{seed}/{workload}/{order}"
                )
            expected_result = _expected_result_manifest(
                result_payload, expected_trace
            )
            observed_result = _read_canonical(
                snapshot_root
                / "manifests"
                / workload
                / f"{order}.result.json"
            )
            if observed_result != expected_result:
                raise ValueError(
                    f"G07 result manifest meaning mismatch: "
                    f"{seed}/{workload}/{order}"
                )


def _validate_normative_kats(snapshot_root: Path, seed: int) -> None:
    if seed not in KATS:
        raise ValueError("G07 KAT seed is not locked")
    expected_tags = TAG_KATS[seed]
    for workload, expected in KATS[seed].items():
        trace_manifests = []
        result_manifests = []
        trace_payloads = []
        result_payloads = []
        for order in ORDERS:
            trace_path = (
                snapshot_root
                / "artifacts"
                / workload
                / f"{order}.trace.bin"
            )
            result_path = (
                snapshot_root
                / "artifacts"
                / workload
                / f"{order}.result.bin"
            )
            trace_payload = trace_path.read_bytes()
            result_payload = result_path.read_bytes()
            trace_payloads.append(trace_payload)
            result_payloads.append(result_payload)
            trace_manifests.append(
                _read_canonical(
                    snapshot_root
                    / "manifests"
                    / workload
                    / f"{order}.trace.json"
                )
            )
            result_manifests.append(
                _read_canonical(
                    snapshot_root
                    / "manifests"
                    / workload
                    / f"{order}.result.json"
                )
            )
        counts = COUNT_KATS[workload]
        sequential = trace_payloads[0]
        if (
            tuple(_sha256(path) for path in (
                snapshot_root
                / "artifacts"
                / workload
                / "sequential.trace.bin",
                snapshot_root
                / "artifacts"
                / workload
                / "random.trace.bin",
            ))
            != expected["traces"]
            or tuple(
                manifest["order_sha256"]
                for manifest in trace_manifests
            )
            != expected["orders"]
            or any(
                _sha256(
                    snapshot_root
                    / "artifacts"
                    / workload
                    / f"{order}.result.bin"
                )
                != expected["result"]
                for order in ORDERS
            )
            or trace_payloads[0] == trace_payloads[1]
            or result_payloads[0] != result_payloads[1]
            or (
                trace_manifests[0]["tile_count"],
                trace_manifests[0]["chunks_per_tile"],
                trace_manifests[0]["request_count"],
                trace_manifests[0]["byte_count"],
                result_manifests[0]["byte_count"],
            )
            != counts
            or sequential[:32].hex() != REQUEST_KATS[workload][0]
            or sequential[-40:-8].hex() != REQUEST_KATS[workload][1]
            or f"{int.from_bytes(sequential[32:40], 'little'):016x}"
            != expected_tags[0]
            or f"{int.from_bytes(sequential[-8:], 'little'):016x}"
            != expected_tags[1]
        ):
            raise ValueError(
                f"G07 trace/request normative KAT mismatch: "
                f"{seed}/{workload}"
            )
        values = struct.unpack(
            f"<{len(result_payloads[0]) // 4}i", result_payloads[0]
        )
        indices = [0, 1, len(values) // 2, len(values) - 2, len(values) - 1]
        samples = [values[index] for index in indices]
        aggregates = (min(values), max(values), sum(values))
        if (
            samples != expected["samples"]
            or aggregates != expected["aggregates"]
            or any(
                [sample["value"] for sample in manifest["samples"]]
                != expected["samples"]
                or (
                    manifest["minimum"],
                    manifest["maximum"],
                    manifest["sum"],
                )
                != expected["aggregates"]
                for manifest in result_manifests
            )
            or tuple(
                f"{value:016x}"
                for value in splitmix_values(seed, workload, 4)
            )
            != expected["splitmix"]
            or permutation(10, seed, workload) != expected["perm10"]
        ):
            raise ValueError(
                f"G07 result/PRNG normative KAT mismatch: "
                f"{seed}/{workload}"
            )
        stress = _stress_from_payload(
            trace_payloads[1], trace_manifests[1]
        )
        if tuple(stress.values()) != expected["stress"]:
            raise ValueError(
                f"G07 stress normative KAT mismatch: {seed}/{workload}"
            )


def _validate_padding_kat() -> None:
    records = (
        (
            "0000000000000000000000000000000020000000000000000000000001001000",
            "dc9537d9086c0dc5",
        ),
        (
            "0100000001000000200000000000000020000000010000000000000001001000",
            "29ab927e3c82f985",
        ),
    )
    trace = b"".join(
        bytes.fromhex(packed)
        + int(tag, 16).to_bytes(8, "little")
        for packed, tag in records
    )
    replayed = replay(
        trace,
        workload="padding",
        k=3,
        n=5,
        tile_n=4,
        request_bytes=32,
        seed=7,
    )
    direct = projection(
        "padding",
        k=3,
        n=5,
        tile_n=4,
        request_bytes=32,
        seed=7,
    )
    if (
        replayed.values != direct
        or direct != (4382, 2387, -5752, -7747, -5122)
        or sha256_bytes(pack_direct(direct))
        != "78b4db13d52ebbedd4858be0c205c8bf6c03922712a42fe8fefc5c4964eceb24"
    ):
        raise ValueError("G07 padding normative KAT mismatch")


def _summary_rows(snapshot_root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for workload in GEOMETRIES:
        trace = _read_canonical(
            snapshot_root
            / "manifests"
            / workload
            / "sequential.trace.json"
        )
        result = _read_canonical(
            snapshot_root
            / "manifests"
            / workload
            / "sequential.result.json"
        )
        rows.append(
            {
                "workload": workload,
                "k": trace["k"],
                "n": trace["n"],
                "tile_count": trace["tile_count"],
                "chunks_per_tile": trace["chunks_per_tile"],
                "request_count": trace["request_count"],
                "trace_bytes": trace["byte_count"],
                "result_bytes": result["byte_count"],
                "result_sha256": result["sha256"],
            }
        )
    return rows


def _alternate_record(snapshot_root: Path) -> dict[str, Any]:
    artifacts: list[dict[str, Any]] = []
    for workload in GEOMETRIES:
        for order in ORDERS:
            trace = _read_canonical(
                snapshot_root
                / "manifests"
                / workload
                / f"{order}.trace.json"
            )
            result = _read_canonical(
                snapshot_root
                / "manifests"
                / workload
                / f"{order}.result.json"
            )
            artifacts.extend(
                [
                    {
                        "artifact_kind": "trace",
                        "workload": workload,
                        "order": order,
                        "byte_count": trace["byte_count"],
                        "sha256": trace["sha256"],
                        "order_sha256": trace["order_sha256"],
                    },
                    {
                        "artifact_kind": "result",
                        "workload": workload,
                        "order": order,
                        "byte_count": result["byte_count"],
                        "sha256": result["sha256"],
                        "order_sha256": trace["order_sha256"],
                    },
                ]
            )
    first = _read_canonical(
        snapshot_root
        / "manifests"
        / "attention"
        / "sequential.trace.json"
    )
    return {
        "schema_version": "varp.g07.alternate.v1",
        "g07_contract_version": first["g07_contract_version"],
        "g07_contract_sha256": first["g07_contract_sha256"],
        "request_contract_version": first["request_contract_version"],
        "request_contract_sha256": first["request_contract_sha256"],
        "seed_hex": f"{ALTERNATE_SEED:016x}",
        "effective_data_seed": ALTERNATE_SEED & 0xFF,
        "artifacts": artifacts,
    }


def _snapshot_stage_events(snapshot_root: Path) -> list[dict[str, Any]]:
    path = snapshot_root / "_stages.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    events = []
    for line in lines:
        event = json.loads(line)
        if canonical_json(event) != line:
            raise ValueError("G07 snapshot stage event is not canonical")
        events.append(event)
    expected_sequence = []
    for workload, (k_size, n_size, _) in GEOMETRIES.items():
        expected_sequence.extend(
            [
                ("direct", workload, None, "start"),
                ("direct", workload, None, "pass"),
                ("replay", workload, "sequential", "start"),
                ("replay", workload, "sequential", "pass"),
                ("replay", workload, "random", "start"),
                ("replay", workload, "random", "pass"),
            ]
        )
        for order in ORDERS:
            trace = _read_canonical(
                snapshot_root
                / "manifests"
                / workload
                / f"{order}.trace.json"
            )
            result = _read_canonical(
                snapshot_root
                / "manifests"
                / workload
                / f"{order}.result.json"
            )
            replay_event = next(
                event
                for event in events
                if event.get("stage") == "replay"
                and event.get("workload") == workload
                and event.get("order") == order
                and event.get("status") == "pass"
            )
            if replay_event != {
                "stage": "replay",
                "workload": workload,
                "order": order,
                "status": "pass",
                "input_trace_sha256": trace["sha256"],
                "result_sha256": result["sha256"],
                "records": trace["request_count"],
                "unique_records": trace["request_count"],
                "contributed_bytes": k_size * n_size,
                "tagged_bytes": trace["request_count"] * 128,
            }:
                raise ValueError(
                    "G07 observed replay stage is not conserved"
                )
        direct_event = next(
            event
            for event in events
            if event.get("stage") == "direct"
            and event.get("workload") == workload
            and event.get("status") == "pass"
        )
        result = _read_canonical(
            snapshot_root
            / "manifests"
            / workload
            / "sequential.result.json"
        )
        if direct_event != {
            "stage": "direct",
            "workload": workload,
            "status": "pass",
            "result_sha256": result["sha256"],
        }:
            raise ValueError("G07 observed direct stage digest mismatch")
    actual_sequence = [
        (
            event.get("stage"),
            event.get("workload"),
            event.get("order"),
            event.get("status"),
        )
        for event in events
    ]
    if actual_sequence != expected_sequence:
        raise ValueError("G07 snapshot stage sequence is invalid")
    for event in events:
        expected_fields = (
            {"stage", "workload", "status"}
            if event["status"] == "start"
            and event["stage"] == "direct"
            else {
                "stage",
                "workload",
                "status",
                "result_sha256",
            }
            if event["stage"] == "direct"
            else {"stage", "workload", "order", "status"}
            if event["status"] == "start"
            else {
                "stage",
                "workload",
                "order",
                "status",
                "input_trace_sha256",
                "result_sha256",
                "records",
                "unique_records",
                "contributed_bytes",
                "tagged_bytes",
            }
        )
        if set(event) != expected_fields:
            raise ValueError("G07 snapshot stage schema is not closed")
    return events


def _correctness(snapshot_root: Path) -> dict[str, Any]:
    events = _snapshot_stage_events(snapshot_root)
    cases: list[dict[str, Any]] = []
    for workload in GEOMETRIES:
        direct = next(
            event
            for event in events
            if event["stage"] == "direct"
            and event["workload"] == workload
            and event["status"] == "pass"
        )
        for order in ORDERS:
            observed = next(
                event
                for event in events
                if event["stage"] == "replay"
                and event["workload"] == workload
                and event["order"] == order
                and event["status"] == "pass"
            )
            cases.append(
                {
                    "workload": workload,
                    "order": order,
                    "input_trace_sha256": observed[
                        "input_trace_sha256"
                    ],
                    "direct": {
                        "stage": "direct",
                        "result_sha256": direct["result_sha256"],
                    },
                    "replay": {
                        "stage": "replay",
                        "result_sha256": observed["result_sha256"],
                        "records": observed["records"],
                        "unique_records": observed["unique_records"],
                        "contributed_bytes": observed[
                            "contributed_bytes"
                        ],
                        "tagged_bytes": observed["tagged_bytes"],
                    },
                    "agreement": (
                        direct["result_sha256"]
                        == observed["result_sha256"]
                    ),
                }
            )
    return {
        "schema_version": "varp.g07.correctness.v1",
        "cases": cases,
    }


def _evidence_stage_events(
    snapshot_root: Path, python_tests: int
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [
        {
            "index": 0,
            "stage": "full_python_regression",
            "status": "pass",
            "tests": python_tests,
        }
    ]
    for observed in _snapshot_stage_events(snapshot_root):
        event = dict(observed)
        event["index"] = len(events)
        events.append(event)
    events.extend(
        [
            {
                "index": len(events),
                "stage": "isolated_determinism",
                "status": "pass",
                "runs": 2,
            },
            {
                "index": len(events) + 1,
                "stage": "alternate_seed_regeneration",
                "status": "pass",
                "seed_hex": f"{ALTERNATE_SEED:016x}",
                "artifacts": 12,
            },
        ]
    )
    return events


def _stress_record(snapshot_root: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for workload in GEOMETRIES:
        path = (
            snapshot_root
            / "artifacts"
            / workload
            / "random.trace.bin"
        )
        manifest = _read_canonical(
            snapshot_root
            / "manifests"
            / workload
            / "random.trace.json"
        )
        rows.append(
            {
                "workload": workload,
                **_stress_from_payload(path.read_bytes(), manifest),
            }
        )
    return {
        "schema_version": "varp.g07.stress.v1",
        "seed_hex": f"{PRIMARY_SEED:016x}",
        "rows": rows,
    }


def _samples_csv(snapshot_root: Path) -> str:
    lines = ["workload,index,value\n"]
    for workload in GEOMETRIES:
        manifest = _read_canonical(
            snapshot_root
            / "manifests"
            / workload
            / "sequential.result.json"
        )
        lines.extend(
            f"{workload},{sample['index']},{sample['value']}\n"
            for sample in manifest["samples"]
        )
    return "".join(lines)


def _workload_csv(rows: list[dict[str, Any]]) -> str:
    fields = [
        "workload",
        "k",
        "n",
        "tile_count",
        "chunks_per_tile",
        "request_count",
        "trace_bytes",
        "result_bytes",
        "result_sha256",
    ]
    lines = [",".join(fields) + "\n"]
    lines.extend(
        ",".join(str(row[field]) for field in fields) + "\n"
        for row in rows
    )
    return "".join(lines)


def _report(
    producer_commit: str,
    contract_digest: str,
    rows: list[dict[str, Any]],
    python_tests: int,
) -> str:
    table = "\n".join(
        (
            f"| `{row['workload']}` | {row['k']} | {row['n']} | "
            f"{row['request_count']} | {row['trace_bytes']} | "
            f"{row['result_bytes']} | `{row['result_sha256']}` |"
        )
        for row in rows
    )
    return f"""# G07 Workload and Reference Report

Producer commit: `{producer_commit}`

Contract: `1.0.0` / `{contract_digest}`

The complete sequential and SplitMix64/Fisher-Yates traces for all three
locked projections were regenerated twice in isolated processes. A
primitive-only direct INT8 projection and an independent bit-level RequestV1
replay produced identical signed-INT32 result bytes for both trace orders.

| Workload | K | N | requests | trace bytes/order | result bytes/order | result SHA-256 |
|---|---:|---:|---:|---:|---:|---|
{table}

Seed 7 is retained in full. Seed 19 was independently generated and its
twelve logical artifact digests are retained for validation. The full Python
regression passed {python_tests} tests.

No timing, bandwidth, model-quality, RTL-compute, or physical-memory claim is
made by G07.
"""


def _claim_audit() -> str:
    return """# G07 Claim Audit

## Supported

- Complete deterministic RequestV1 traces for the three locked projection
  geometries at seeds 7 and 19.
- Exact FNV payload tags, direct/replay signed-INT32 agreement, and
  sequential/random result equivalence.
- The five recorded random-order stress integers as descriptive properties.

## Excluded

- Model accuracy, calibration, attention behavior, RTL computation, G06
  payload correctness, physical memory contents, timing, bandwidth, energy,
  and product performance.
"""


def _checksums(run_dir: Path) -> None:
    lines = []
    for path in sorted(run_dir.rglob("*")):
        if path.is_file() and path.name != "checksums.sha256":
            lines.append(
                f"{_sha256(path)}  {path.relative_to(run_dir)}\n"
            )
    (run_dir / "checksums.sha256").write_text(
        "".join(lines), encoding="utf-8"
    )


def _required_evidence_paths() -> set[str]:
    paths = {
        "checksums.sha256",
        "claim_audit.md",
        "clean_source_manifest.json",
        "environment.json",
        "logs/stages.jsonl",
        "processed/alternate_seed.json",
        "processed/correctness.json",
        "processed/determinism.json",
        "processed/stress_summary.json",
        "processed/workload_summary.json",
        "report.md",
        "samples/result_samples.csv",
    }
    for workload in GEOMETRIES:
        for order in ORDERS:
            paths.add(f"artifacts/{workload}/{order}.trace.bin")
            paths.add(f"artifacts/{workload}/{order}.result.bin")
            paths.add(f"manifests/{workload}/{order}.trace.json")
            paths.add(f"manifests/{workload}/{order}.result.json")
    return paths


def _test_stage(source_root: Path = ROOT) -> tuple[str, int]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(source_root / "src")
    environment["VARP_DRAMSIM3_ROOT"] = os.environ.get(
        "VARP_DRAMSIM3_ROOT",
        str(ROOT / "build/deps/DRAMsim3"),
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            "tests",
            "-v",
        ],
        cwd=source_root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    log = completed.stdout + completed.stderr
    match = re.search(r"Ran (\d+) tests?", log)
    if completed.returncode or match is None or "\nOK\n" not in log:
        raise RuntimeError("G07 clean full Python regression failed")
    return log, int(match.group(1))


def produce(destination: Path, producer_commit: str) -> None:
    if destination.exists():
        raise ValueError("evidence destination already exists")
    _, python_tests = _test_stage()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="g07-snapshots-", dir=destination.parent
    ) as temporary:
        root = Path(temporary)
        primary_a = root / "primary-a"
        primary_b = root / "primary-b"
        alternate = root / "alternate"
        _subprocess_snapshot(primary_a, PRIMARY_SEED)
        _subprocess_snapshot(primary_b, PRIMARY_SEED)
        if _file_map(primary_a) != _file_map(primary_b):
            raise RuntimeError("isolated G07 primary snapshots differ")
        _subprocess_snapshot(alternate, ALTERNATE_SEED)
        destination.mkdir()
        shutil.copytree(
            primary_a / "artifacts", destination / "artifacts"
        )
        shutil.copytree(
            primary_a / "manifests", destination / "manifests"
        )
        rows = _summary_rows(primary_a)
        _write_canonical(
            destination / "processed/workload_summary.json",
            {
                "schema_version": "varp.g07.workloads.v1",
                "seed_hex": f"{PRIMARY_SEED:016x}",
                "rows": rows,
            },
        )
        _write_canonical(
            destination / "processed/stress_summary.json",
            _stress_record(primary_a),
        )
        correctness = _correctness(primary_a)
        _write_canonical(
            destination / "processed/correctness.json", correctness
        )
        _write_canonical(
            destination / "processed/alternate_seed.json",
            _alternate_record(alternate),
        )
        deterministic_files = {
            path: digest
            for path, digest in _file_map(primary_a).items()
            if path.startswith("artifacts/")
            or path.startswith("manifests/")
        }
        _write_canonical(
            destination / "processed/determinism.json",
            {
                "schema_version": "varp.g07.determinism.v1",
                "seed_hex": f"{PRIMARY_SEED:016x}",
                "isolated_runs": 2,
                "byte_identical": True,
                "files": [
                    {"path": path, "sha256": digest}
                    for path, digest in deterministic_files.items()
                ],
            },
        )
        samples = destination / "samples/result_samples.csv"
        samples.parent.mkdir(parents=True)
        samples.write_text(_samples_csv(primary_a), encoding="utf-8")
        logs = destination / "logs"
        logs.mkdir()
        events = _evidence_stage_events(primary_a, python_tests)
        (logs / "stages.jsonl").write_bytes(
            b"".join(canonical_json(event) for event in events)
        )

    digest = contract_sha256(ROOT)
    _write_canonical(
        destination / "environment.json",
        {
            "schema_version": "varp.g07.environment.v1",
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "system": platform.system(),
            "machine": platform.machine(),
        },
    )
    inputs = []
    for relative in _source_inputs(ROOT):
        path = ROOT / relative
        if not path.is_file():
            raise RuntimeError(f"missing clean G07 input: {relative}")
        inputs.append({"path": relative, "sha256": _sha256(path)})
    _write_canonical(
        destination / "clean_source_manifest.json",
        {
            "schema_version": "varp.g07.source.v1",
            "producer_commit": producer_commit,
            "g07_contract_version": CONTRACT_VERSION,
            "g07_contract_sha256": digest,
            "inputs": inputs,
        },
    )
    report = _report(producer_commit, digest, rows, python_tests)
    (destination / "report.md").write_text(report, encoding="utf-8")
    (destination / "claim_audit.md").write_text(
        _claim_audit(), encoding="utf-8"
    )
    _checksums(destination)


def generate(run_id: str = DEFAULT_RUN_ID) -> Path:
    _safe_run_id(run_id)
    if git("status", "--short"):
        raise RuntimeError("G07 evidence requires a clean producer worktree")
    producer = git("rev-parse", "HEAD")
    clean_parent = ROOT / "build/g07-clean-room"
    if clean_parent.exists():
        shutil.rmtree(clean_parent)
    clean_source = clean_parent / "source"
    extract_clean_source(producer, clean_source)
    temporary = clean_parent / "evidence"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(clean_source / "src")
    environment["VARP_DRAMSIM3_ROOT"] = str(
        ROOT / "build/deps/DRAMsim3"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "varp.g07",
            "produce",
            "--output",
            str(temporary),
            "--producer-commit",
            producer,
        ],
        cwd=clean_source,
        env=environment,
        capture_output=True,
        text=True,
        timeout=1200,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            "clean-archive G07 production failed: "
            + completed.stderr.strip()
        )
    target = ROOT / "results/runs" / run_id
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(temporary, target)
    reports = ROOT / "results/reports"
    tables = ROOT / "results/tables"
    reports.mkdir(parents=True, exist_ok=True)
    tables.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        target / "report.md",
        reports / "G07_workload_reference_report.md",
    )
    summary = _read_canonical(
        target / "processed/workload_summary.json"
    )
    (tables / "G07_workload_summary.csv").write_text(
        _workload_csv(summary["rows"]), encoding="utf-8"
    )
    return target


def _validate_checksums(run_dir: Path) -> int:
    actual_paths = {
        str(path.relative_to(run_dir))
        for path in run_dir.rglob("*")
        if path.is_file()
    }
    if actual_paths != _required_evidence_paths():
        raise ValueError("G07 evidence file inventory is not exact")
    checksum_path = run_dir / "checksums.sha256"
    lines = checksum_path.read_text(encoding="utf-8").splitlines()
    expected_paths = {
        str(path.relative_to(run_dir))
        for path in run_dir.rglob("*")
        if path.is_file() and path.name != "checksums.sha256"
    }
    observed: set[str] = set()
    previous = ""
    for line in lines:
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if match is None:
            raise ValueError("malformed G07 checksum line")
        digest, relative = match.groups()
        if relative <= previous or relative in observed:
            raise ValueError("G07 checksum paths are not unique lexical order")
        previous = relative
        observed.add(relative)
        path = run_dir / relative
        if not path.is_file() or _sha256(path) != digest:
            raise ValueError(f"G07 checksum mismatch: {relative}")
    if observed != expected_paths:
        raise ValueError("G07 checksum inventory is not exact")
    return len(lines)


def _validate_manifest_fields(root: Path) -> None:
    for workload in GEOMETRIES:
        for order in ORDERS:
            trace = _read_canonical(
                root
                / "manifests"
                / workload
                / f"{order}.trace.json"
            )
            result = _read_canonical(
                root
                / "manifests"
                / workload
                / f"{order}.result.json"
            )
            if set(trace) != TRACE_FIELDS or set(result) != RESULT_FIELDS:
                raise ValueError("G07 artifact manifest schema is not closed")
            if any(
                isinstance(value, bool)
                for manifest in (trace, result)
                for value in manifest.values()
                if isinstance(value, (int, bool))
            ):
                raise ValueError("G07 manifest has boolean integer")
            if any(set(sample) != {"index", "value"} for sample in result["samples"]):
                raise ValueError("G07 result sample schema is not closed")


def _compare_primary(run_dir: Path, snapshot_root: Path) -> None:
    for category in ("artifacts", "manifests"):
        retained = _file_map(run_dir / category)
        regenerated = _file_map(snapshot_root / category)
        if retained != regenerated:
            raise ValueError(
                f"G07 retained {category} differ from regeneration"
            )


def _validate_producer_commit(commit: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("G07 producer commit must be a full lowercase SHA")
    completed = subprocess.run(
        ["git", "cat-file", "-t", commit],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    if completed.returncode or completed.stdout.strip() != "commit":
        raise ValueError("G07 producer commit is unavailable")


def _source_blob(commit: str, relative: str) -> bytes:
    completed = subprocess.run(
        ["git", "show", f"{commit}:{relative}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if completed.returncode:
        raise ValueError(f"G07 producer blob is unavailable: {relative}")
    return completed.stdout


def validate(run_id: str = DEFAULT_RUN_ID) -> dict[str, Any]:
    _safe_run_id(run_id)
    run_dir = ROOT / "results/runs" / run_id
    if not run_dir.is_dir():
        raise ValueError("G07 evidence directory is missing")
    checksums = _validate_checksums(run_dir)
    _validate_manifest_fields(run_dir)
    source = _read_canonical(run_dir / "clean_source_manifest.json")
    if (
        set(source)
        != {
            "schema_version",
            "producer_commit",
            "g07_contract_version",
            "g07_contract_sha256",
            "inputs",
        }
        or source["schema_version"] != "varp.g07.source.v1"
        or source["g07_contract_version"] != CONTRACT_VERSION
        or any(set(item) != {"path", "sha256"} for item in source["inputs"])
    ):
        raise ValueError("G07 clean source manifest is invalid")
    source_paths = [item["path"] for item in source["inputs"]]
    if (
        source_paths != sorted(set(source_paths))
        or "docs/decisions/G07_workload_reference_contract.md"
        not in source_paths
        or any(
            not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
            for item in source["inputs"]
        )
    ):
        raise ValueError("G07 clean source input schema is invalid")
    _validate_producer_commit(source["producer_commit"])
    for item in source["inputs"]:
        blob = _source_blob(source["producer_commit"], item["path"])
        if sha256_bytes(blob) != item["sha256"]:
            raise ValueError(f"G07 source blob mismatch: {item['path']}")
    contract_item = next(
        item
        for item in source["inputs"]
        if item["path"]
        == "docs/decisions/G07_workload_reference_contract.md"
    )
    if source["g07_contract_sha256"] != contract_item["sha256"]:
        raise ValueError("G07 contract source identity mismatch")

    with tempfile.TemporaryDirectory(prefix="g07-validation-") as temporary:
        root = Path(temporary)
        producer_source = root / "source"
        extract_clean_source(source["producer_commit"], producer_source)
        if [item["path"] for item in source["inputs"]] != list(
            _source_inputs(producer_source)
        ):
            raise ValueError("G07 clean source input inventory mismatch")
        _validate_plugin_manifests(producer_source)
        primary = root / "primary-a"
        primary_b = root / "primary-b"
        alternate = root / "alternate"
        _subprocess_snapshot(primary, PRIMARY_SEED, producer_source)
        _subprocess_snapshot(primary_b, PRIMARY_SEED, producer_source)
        _subprocess_snapshot(alternate, ALTERNATE_SEED, producer_source)
        if _file_map(primary) != _file_map(primary_b):
            raise ValueError("G07 validator isolated primary runs differ")
        _validate_artifact_manifests(
            primary, PRIMARY_SEED, producer_source
        )
        _validate_artifact_manifests(
            alternate, ALTERNATE_SEED, producer_source
        )
        _validate_normative_kats(primary, PRIMARY_SEED)
        _validate_normative_kats(alternate, ALTERNATE_SEED)
        _validate_padding_kat()
        _compare_primary(run_dir, primary)
        if _read_canonical(
            run_dir / "processed/alternate_seed.json"
        ) != _alternate_record(alternate):
            raise ValueError("G07 alternate digest record mismatch")

        expected_rows = _summary_rows(primary)
        if _read_canonical(
            run_dir / "processed/workload_summary.json"
        ) != {
            "schema_version": "varp.g07.workloads.v1",
            "seed_hex": f"{PRIMARY_SEED:016x}",
            "rows": expected_rows,
        }:
            raise ValueError("G07 workload summary mismatch")
        if _read_canonical(
            run_dir / "processed/stress_summary.json"
        ) != _stress_record(primary):
            raise ValueError("G07 stress summary mismatch")
        if _read_canonical(
            run_dir / "processed/correctness.json"
        ) != _correctness(primary):
            raise ValueError("G07 correctness record mismatch")
        if (
            run_dir / "samples/result_samples.csv"
        ).read_text(encoding="utf-8") != _samples_csv(primary):
            raise ValueError("G07 result samples mismatch")
        _, python_tests = _test_stage(producer_source)
        stage_lines = (
            run_dir / "logs/stages.jsonl"
        ).read_bytes().splitlines(keepends=True)
        stages = []
        for line in stage_lines:
            event = json.loads(line)
            if canonical_json(event) != line:
                raise ValueError("G07 evidence stage event is not canonical")
            stages.append(event)
        if stages != _evidence_stage_events(primary, python_tests):
            raise ValueError("G07 evidence stage log mismatch")

    determinism = _read_canonical(
        run_dir / "processed/determinism.json"
    )
    expected_files = [
        {"path": path, "sha256": digest}
        for path, digest in _file_map(run_dir).items()
        if path.startswith("artifacts/") or path.startswith("manifests/")
    ]
    if determinism != {
        "schema_version": "varp.g07.determinism.v1",
        "seed_hex": f"{PRIMARY_SEED:016x}",
        "isolated_runs": 2,
        "byte_identical": True,
        "files": expected_files,
    }:
        raise ValueError("G07 determinism record mismatch")
    report = _report(
        source["producer_commit"],
        source["g07_contract_sha256"],
        _summary_rows(run_dir),
        python_tests,
    )
    if (run_dir / "report.md").read_text(encoding="utf-8") != report:
        raise ValueError("G07 report mismatch")
    if (run_dir / "claim_audit.md").read_text(
        encoding="utf-8"
    ) != _claim_audit():
        raise ValueError("G07 claim audit mismatch")
    environment = _read_canonical(run_dir / "environment.json")
    if set(environment) != {
        "schema_version",
        "python",
        "implementation",
        "system",
        "machine",
    }:
        raise ValueError("G07 environment schema is not closed")
    return {
        "goal": "G07",
        "run_id": run_id,
        "status": "valid",
        "producer_commit": source["producer_commit"],
        "contract_sha256": source["g07_contract_sha256"],
        "checksums": checksums,
        "python_tests": python_tests,
        "workloads": list(GEOMETRIES),
        "orders": list(ORDERS),
        "replayed": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    snapshot_parser = subparsers.add_parser("snapshot")
    snapshot_parser.add_argument("--output", type=Path, required=True)
    snapshot_parser.add_argument("--seed", type=int, required=True)
    produce_parser = subparsers.add_parser("produce")
    produce_parser.add_argument("--output", type=Path, required=True)
    produce_parser.add_argument("--producer-commit", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            print(generate(args.run_id))
        elif args.command == "validate":
            print(
                json.dumps(
                    validate(args.run_id),
                    indent=2,
                    sort_keys=True,
                )
            )
        elif args.command == "snapshot":
            snapshot(args.output, args.seed)
        else:
            produce(args.output, args.producer_commit)
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"G07 FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
