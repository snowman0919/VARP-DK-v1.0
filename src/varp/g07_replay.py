"""Independent bit-level G07 trace replay reference."""

from __future__ import annotations

from dataclasses import dataclass
import struct
from typing import Callable


_MASK64 = (1 << 64) - 1


@dataclass(frozen=True)
class ReplayResult:
    values: tuple[int, ...]
    records: int
    unique_records: int
    contributed_bytes: int
    tagged_bytes: int


def _signed_int8(value: int) -> int:
    return value - 256 if value >= 128 else value


def _fnv1a64(payload: bytes) -> int:
    value = 0xCBF29CE484222325
    for byte in payload:
        value ^= byte
        value = (value * 0x100000001B3) & _MASK64
    return value


def _field(bits: int, offset: int, width: int) -> int:
    return (bits >> offset) & ((1 << width) - 1)


def _decode(payload: bytes) -> dict[str, int]:
    if len(payload) != 32:
        raise ValueError("RequestV1 record must be 32 bytes")
    bits = int.from_bytes(payload, "little")
    return {
        "request_id": _field(bits, 0, 32),
        "sequence_id": _field(bits, 32, 32),
        "address_bytes": _field(bits, 64, 64),
        "length_bytes": _field(bits, 128, 32),
        "tile_id": _field(bits, 160, 32),
        "stream_id": _field(bits, 192, 16),
        "burst_index": _field(bits, 208, 16),
        "burst_count": _field(bits, 224, 16),
        "operation": _field(bits, 240, 2),
        "traffic_class": _field(bits, 242, 2),
        "flags": _field(bits, 244, 4),
        "reserved": _field(bits, 248, 8),
    }


def _expected_requests(
    k_size: int,
    n_size: int,
    tile_n: int,
    request_bytes: int,
) -> list[dict[str, int]]:
    stride = ((k_size * tile_n + 31) // 32) * 32
    tiles = (n_size + tile_n - 1) // tile_n
    result: list[dict[str, int]] = []
    request_id = 0
    for tile in range(tiles):
        columns = min(tile_n, n_size - tile * tile_n)
        tile_bytes = k_size * columns
        chunks = (tile_bytes + request_bytes - 1) // request_bytes
        for burst in range(chunks):
            remaining = tile_bytes - burst * request_bytes
            length = min(
                request_bytes, ((remaining + 31) // 32) * 32
            )
            result.append(
                {
                    "request_id": request_id,
                    "sequence_id": request_id,
                    "address_bytes": tile * stride
                    + burst * request_bytes,
                    "length_bytes": length,
                    "tile_id": tile,
                    "stream_id": 0,
                    "burst_index": burst,
                    "burst_count": chunks,
                    "operation": 0,
                    "traffic_class": 0,
                    "flags": 1 if burst + 1 == chunks else 0,
                    "reserved": 0,
                }
            )
            request_id += 1
    return result


def replay(
    trace: bytes,
    *,
    workload: str,
    k: int,
    n: int,
    tile_n: int,
    request_bytes: int,
    seed: int,
    poll: Callable[[], None] | None = None,
) -> ReplayResult:
    if not isinstance(workload, str) or not workload:
        raise ValueError("workload must be a nonempty string")
    if (
        not isinstance(seed, int)
        or isinstance(seed, bool)
        or not 0 <= seed < 1 << 53
    ):
        raise ValueError("seed must be an exact JSON integer")
    if min(k, n, tile_n, request_bytes) <= 0 or request_bytes % 32:
        raise ValueError("invalid replay geometry")
    if len(trace) % 40:
        raise ValueError("trace byte count is not a multiple of 40")

    expected = _expected_requests(k, n, tile_n, request_bytes)
    if len(trace) // 40 != len(expected):
        raise ValueError("trace record count differs from geometry")
    seen = bytearray(len(expected))
    activations = tuple(
        _signed_int8(
            (
                (seed ^ 0xA5A5A5A5A5A5A5A5)
                + index * 0x45D9F3B
            )
            & 0xFF
        )
        for index in range(k)
    )
    values = [0] * n
    contributed = 0
    tagged = 0
    for start in range(0, len(trace), 40):
        if poll is not None and (start // 40) % 1024 == 0:
            poll()
        fields = _decode(trace[start : start + 32])
        request_id = fields["request_id"]
        if request_id >= len(expected):
            raise ValueError("trace contains an unknown request ID")
        if seen[request_id]:
            raise ValueError("trace contains a duplicate request ID")
        if fields != expected[request_id]:
            raise ValueError("trace RequestV1 bits differ from geometry")
        seen[request_id] = 1
        payload = bytes(
            (
                seed
                + fields["address_bytes"]
                + offset * 0x9E3779B1
            )
            & 0xFF
            for offset in range(fields["length_bytes"])
        )
        tag = int.from_bytes(trace[start + 32 : start + 40], "little")
        if tag != _fnv1a64(payload):
            raise ValueError("trace payload tag mismatch")
        tagged += len(payload)
        tile = fields["tile_id"]
        valid_columns = min(tile_n, n - tile * tile_n)
        valid_bytes = k * valid_columns
        for offset, byte in enumerate(payload):
            local = fields["burst_index"] * request_bytes + offset
            if local >= valid_bytes:
                continue
            column = local // k
            index = local % k
            output = tile * tile_n + column
            values[output] += activations[index] * _signed_int8(byte)
            contributed += 1

    if any(value == 0 for value in seen):
        raise ValueError("trace is incomplete")
    for value in values:
        if not -(1 << 31) <= value < (1 << 31):
            raise OverflowError("G07 replay result exceeds signed INT32")
    return ReplayResult(
        values=tuple(values),
        records=len(expected),
        unique_records=sum(seen),
        contributed_bytes=contributed,
        tagged_bytes=tagged,
    )


def packed_result(values: tuple[int, ...]) -> bytes:
    for value in values:
        if not -(1 << 31) <= value < (1 << 31):
            raise OverflowError("G07 result is not signed INT32")
    return struct.pack(f"<{len(values)}i", *values)
