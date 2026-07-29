"""Deterministic golden trace shared conceptually with the Scala SDK test."""

from __future__ import annotations

import hashlib

from varp.generated_contract import Request
from varp.plugins.api import Geometry, QueueEntry
from varp.plugins.registry import PluginRegistry


def request(request_id: int, address: int) -> Request:
    return Request(
        request_id=request_id,
        sequence_id=request_id,
        address_bytes=address,
        length_bytes=128,
        tile_id=request_id,
        stream_id=0,
        burst_index=0,
        burst_count=1,
        operation=0,
        traffic_class=0,
        flags=0,
        reserved=0,
    )


def _queue_order(policy: object, entries: list[QueueEntry]) -> str:
    remaining = list(entries)
    order: list[str] = []
    while remaining:
        index = policy.select(remaining, now=20)
        order.append(str(remaining.pop(index).request.request_id))
    return ",".join(order)


def golden_lines(registry: PluginRegistry | None = None) -> tuple[str, ...]:
    registry = registry or PluginRegistry.discover()
    requests = [request(1, 0), request(2, 128), request(3, 4096)]
    entries = [
        QueueEntry(requests[0], accepted_at=10, priority=1),
        QueueEntry(requests[1], accepted_at=5, priority=3),
        QueueEntry(requests[2], accepted_at=10, priority=2),
    ]
    lines = [
        "registry="
        + ",".join(f"{kind}/{name}" for kind, name in registry.keys())
    ]
    names_by_kind = {
        kind: tuple(
            name
            for record_kind, name in registry.keys()
            if record_kind == kind
        )
        for kind in ("queue", "mapping", "prefetch", "workload")
    }
    for name in names_by_kind["queue"]:
        lines.append(
            f"queue.{name}="
            + _queue_order(registry.create("queue", name), entries)
        )
    geometry = Geometry(4, 1, 2, 64, 4, 128)
    addresses = (0, 128, 512, 2048, 4096)
    for name in names_by_kind["mapping"]:
        mapper = registry.create("mapping", name)
        mapped = [
            mapper.map(request(index, address), geometry)
            for index, address in enumerate(addresses)
        ]
        lines.append(
            f"mapping.{name}="
            + ",".join(
                f"{item.channel}:{item.rank}:{item.bank}:"
                f"{item.row}:{item.column}"
                for item in mapped
            )
        )
    seed_request = request(7, 0x2000)
    for name in names_by_kind["prefetch"]:
        policy = registry.create("prefetch", name)
        policy.observe(seed_request)
        lines.append(
            f"prefetch.{name}="
            + ",".join(
                f"{item.address_bytes}:{item.length_bytes}:"
                f"{item.tile_id}:{item.stream_id}"
                for item in policy.candidates()
            )
        )
    for name in names_by_kind["workload"]:
        workload = registry.create("workload", name)
        generated = workload.generate(limit=3)
        lines.append(
            f"workload.{name}={workload.k}x{workload.n}:"
            f"{workload.request_count}:"
            f"{workload.expected_data_tag(generated[0]):016x}:"
            + ",".join(item.pack().hex() for item in generated)
        )
    return tuple(lines)


def golden_sha256(lines: tuple[str, ...] | None = None) -> str:
    payload = "\n".join(lines or golden_lines()) + "\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
