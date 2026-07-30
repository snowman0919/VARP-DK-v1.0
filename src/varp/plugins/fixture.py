"""Canonical JSONL cases shared by Python, Scala, and Verilated RTL."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from varp.plugins.api import Geometry, QueueEntry
from varp.plugins.golden import request
from varp.plugins.registry import PluginRegistry


ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "plugins/golden/g03_policy_cases.jsonl"
HASH_FILE = ROOT / "plugins/golden/g03_policy_cases.sha256"
GEOMETRY = Geometry(4, 1, 2, 64, 4, 128)


def cases() -> tuple[dict[str, Any], ...]:
    return tuple(
        json.loads(line)
        for line in FIXTURE.read_text(encoding="utf-8").splitlines()
        if line
    )


def fixture_sha256() -> str:
    return hashlib.sha256(FIXTURE.read_bytes()).hexdigest()


def _request_with_metadata(
    *,
    address: int,
    length: int = 128,
    tile: int = 0,
    stream: int = 0,
    burst_index: int = 0,
    is_prefetch: bool = False,
):
    value = request(tile, address)
    return value.__class__(
        request_id=tile,
        sequence_id=tile,
        address_bytes=address,
        length_bytes=length,
        tile_id=tile,
        stream_id=stream,
        burst_index=burst_index,
        burst_count=max(1, burst_index + 1),
        operation=0,
        traffic_class=1 if is_prefetch else 0,
        flags=0,
        reserved=0,
    )


def _prefetch_request(value: str):
    fields = list(map(int, value.split(":")))
    if len(fields) not in (5, 7):
        raise ValueError("prefetch observation must have 5 or 7 fields")
    address, length, tile, stream, is_prefetch = fields[:5]
    occupancy, depth = fields[5:] if len(fields) == 7 else (0, 8)
    return (
        _request_with_metadata(
            address=address,
            length=length,
            tile=tile,
            stream=stream,
            is_prefetch=bool(is_prefetch),
        ),
        bool(is_prefetch),
        occupancy,
        depth,
    )


def validate_policy_fixture(
    registry: PluginRegistry | None = None,
) -> dict[str, Any]:
    registry = registry or PluginRegistry.discover()
    digest = fixture_sha256()
    expected_digest = HASH_FILE.read_text(encoding="utf-8").split()[0]
    if digest != expected_digest:
        raise ValueError("canonical G03 fixture SHA-256 mismatch")
    counts = {kind: 0 for kind in ("mapping", "queue", "prefetch", "workload")}
    covered = {kind: set() for kind in counts}
    for item in cases():
        kind = item["kind"]
        policy_name = item["policy"]
        counts[kind] += 1
        covered[kind].add(policy_name)
        if kind == "mapping":
            location = registry.create("mapping", policy_name).map(
                _request_with_metadata(
                    address=item["address_bytes"],
                    tile=item.get("tile_id", 0),
                    stream=item.get("stream_id", 0),
                    burst_index=item.get("burst_index", 0),
                ),
                GEOMETRY,
            )
            actual = (
                f"{location.channel}:{location.rank}:{location.bank}:"
                f"{location.row}:{location.column}"
            )
        elif kind == "queue":
            policy = registry.create("queue", policy_name)
            entries = [
                QueueEntry(
                    request(identifier, 0),
                    accepted_at,
                    priority,
                )
                for identifier, accepted_at, priority in (
                    map(int, entry.split(":"))
                    for entry in item["entries"].split(",")
                )
            ]
            order = []
            while entries:
                index = policy.select(entries, item["now"])
                order.append(str(entries.pop(index).request.request_id))
            actual = ",".join(order)
        elif kind == "prefetch":
            params = {
                field: item[field]
                for field in (
                    "distance_tiles",
                    "tile_stride_bytes",
                    "address_limit",
                )
                if field in item
            }
            policy = registry.create(
                "prefetch", policy_name, params=params
            )
            produced = []
            for observation in item["observations"].split(","):
                demand, is_prefetch, occupancy, depth = _prefetch_request(
                    observation
                )
                if not policy.observe(
                    demand,
                    is_prefetch=is_prefetch,
                    memory_queue_occupancy=occupancy,
                    memory_queue_depth=depth,
                ):
                    raise ValueError("fixture observation was backpressured")
                for candidate in policy.candidates():
                    produced.append(
                        f"{candidate.address_bytes}:"
                        f"{candidate.length_bytes}:"
                        f"{candidate.tile_id}:{candidate.stream_id}"
                    )
                    policy.accept(candidate)
            actual = ",".join(produced)
        elif kind == "workload":
            workload = registry.create("workload", policy_name)
            workload.configure(seed=item["seed"])
            generated = workload.generate(limit=3)
            actual = {
                "count": workload.request_count,
                "first3": ",".join(value.pack().hex() for value in generated),
                "tag": f"{workload.expected_data_tag(generated[0]):016x}",
            }
            expected = {
                "count": item["expected_count"],
                "first3": item["expected_first3"],
                "tag": item["expected_tag"],
            }
            if actual != expected:
                raise ValueError(
                    f"fixture mismatch for {kind}/{policy_name}: "
                    f"{actual} != {expected}"
                )
            continue
        else:
            raise ValueError(f"unknown fixture kind: {kind}")
        if actual != item["expected"]:
            raise ValueError(
                f"fixture mismatch for {kind}/{policy_name}: "
                f"{actual} != {item['expected']}"
            )
    for kind in counts:
        discovered = {
            name for record_kind, name in registry.keys() if record_kind == kind
        }
        if covered[kind] != discovered:
            raise ValueError(
                f"fixture coverage mismatch for {kind}: "
                f"{covered[kind]} != {discovered}"
            )
    return {"sha256": digest, "counts": counts}
