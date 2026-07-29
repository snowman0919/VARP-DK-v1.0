"""G07 trace production from the locked G03 workload plugins."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct
from typing import Any, Callable

from varp.generated_contract import CONTRACT_SHA256, SCHEMA_VERSION
from varp.plugins.workload import (
    AttentionWorkload,
    LmHeadWorkload,
    MlpWorkload,
)


MASK64 = (1 << 64) - 1
CONTRACT_VERSION = "1.0.0"
PLUGIN_API_VERSION = "1.0.0"
PLUGIN_IMPLEMENTATION_VERSION = "1.0.0"
DOMAINS = {
    "attention": 0xBE5506CB0BB8F779,
    "lm_head": 0xF18AC3915614BEAD,
    "mlp": 0x07FE5B19175EBDC4,
}
GEOMETRIES = {
    "attention": (1024, 1152, AttentionWorkload),
    "lm_head": (1152, 4096, LmHeadWorkload),
    "mlp": (1152, 6912, MlpWorkload),
}
ORDERS = ("sequential", "random")


@dataclass(frozen=True)
class TraceArtifact:
    payload: bytes
    request_ids: tuple[int, ...]
    addresses: tuple[int, ...]
    manifest: dict[str, Any]


def canonical_json(payload: Any) -> bytes:
    return (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def splitmix_values(seed: int, workload: str, count: int) -> tuple[int, ...]:
    state = (seed ^ DOMAINS[workload]) & MASK64
    result: list[int] = []
    for _ in range(count):
        state = (state + 0x9E3779B97F4A7C15) & MASK64
        value = state
        value = (
            (value ^ (value >> 30)) * 0xBF58476D1CE4E5B9
        ) & MASK64
        value = (
            (value ^ (value >> 27)) * 0x94D049BB133111EB
        ) & MASK64
        result.append((value ^ (value >> 31)) & MASK64)
    return tuple(result)


def permutation(count: int, seed: int, workload: str) -> tuple[int, ...]:
    order = list(range(count))
    for index, value in zip(
        range(count - 1, 0, -1),
        splitmix_values(seed, workload, max(0, count - 1)),
        strict=True,
    ):
        swap = value % (index + 1)
        order[index], order[swap] = order[swap], order[index]
    return tuple(order)


def _order_sha256(request_ids: tuple[int, ...]) -> str:
    digest = hashlib.sha256()
    for request_id in request_ids:
        digest.update(struct.pack("<I", request_id))
    return digest.hexdigest()


def build_trace(
    workload: str,
    order: str,
    seed: int,
    contract_sha256: str,
    poll: Callable[[], None] | None = None,
) -> TraceArtifact:
    if workload not in GEOMETRIES or order not in ORDERS:
        raise ValueError("unknown G07 workload or order")
    if (
        not isinstance(seed, int)
        or isinstance(seed, bool)
        or not 0 <= seed < 1 << 53
    ):
        raise ValueError("seed must be an exact JSON integer")
    k_size, n_size, constructor = GEOMETRIES[workload]
    plugin = constructor(seed=seed)
    if poll is None:
        requests = plugin.generate()
    else:
        generated = []
        plugin.reset()
        for position in range(plugin.request_count):
            if position % 1024 == 0:
                poll()
            generated.append(plugin.next_request())
        plugin.reset()
        requests = tuple(generated)
    indices = (
        tuple(range(len(requests)))
        if order == "sequential"
        else permutation(len(requests), seed, workload)
    )
    parts: list[bytes] = []
    ids: list[int] = []
    addresses: list[int] = []
    for position, index in enumerate(indices):
        if poll is not None and position % 1024 == 0:
            poll()
        request = requests[index]
        parts.append(request.pack())
        parts.append(
            plugin.expected_data_tag(request).to_bytes(8, "little")
        )
        ids.append(request.request_id)
        addresses.append(request.address_bytes)
    payload = b"".join(parts)
    request_ids = tuple(ids)
    tile_count = n_size // 4
    chunks = (k_size * 4) // 128
    manifest = {
        "schema_version": "varp.g07.trace.v1",
        "artifact_kind": "trace",
        "g07_contract_version": CONTRACT_VERSION,
        "g07_contract_sha256": contract_sha256,
        "request_contract_version": SCHEMA_VERSION,
        "request_contract_sha256": CONTRACT_SHA256,
        "workload_plugin_api_version": PLUGIN_API_VERSION,
        "workload_plugin_implementation_version":
            PLUGIN_IMPLEMENTATION_VERSION,
        "workload": workload,
        "k": k_size,
        "n": n_size,
        "tile_k": 16,
        "tile_n": 4,
        "request_bytes": 128,
        "record_size": 40,
        "tile_count": tile_count,
        "chunks_per_tile": chunks,
        "request_count": len(requests),
        "seed_hex": f"{seed:016x}",
        "effective_data_seed": seed & 0xFF,
        "order": order,
        "byte_count": len(payload),
        "sha256": sha256_bytes(payload),
        "order_sha256": _order_sha256(request_ids),
    }
    return TraceArtifact(
        payload=payload,
        request_ids=request_ids,
        addresses=tuple(addresses),
        manifest=manifest,
    )


def stress_summary(artifact: TraceArtifact) -> dict[str, int]:
    ids = artifact.request_ids
    addresses = artifact.addresses
    return {
        "fixed_points": sum(
            request_id == position
            for position, request_id in enumerate(ids)
        ),
        "displacement_sum": sum(
            abs(position - request_id)
            for position, request_id in enumerate(ids)
        ),
        "displacement_max": max(
            abs(position - request_id)
            for position, request_id in enumerate(ids)
        ),
        "backward_address_steps": sum(
            right < left
            for left, right in zip(addresses, addresses[1:])
        ),
        "max_abs_address_jump": max(
            abs(right - left)
            for left, right in zip(addresses, addresses[1:])
        ),
    }


def contract_sha256(root: Path) -> str:
    return hashlib.sha256(
        (root / "docs/decisions/G07_workload_reference_contract.md")
        .read_bytes()
    ).hexdigest()
