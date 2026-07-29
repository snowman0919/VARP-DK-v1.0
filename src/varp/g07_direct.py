"""Independent primitive-only G07 projection reference."""

from __future__ import annotations

from functools import lru_cache
import struct
from typing import Callable


def _signed_int8(value: int) -> int:
    return value - 256 if value >= 128 else value


@lru_cache(maxsize=32)
def _projection_cached(
    k_size: int,
    n_size: int,
    tile_n: int,
    request_bytes: int,
    effective_seed: int,
) -> tuple[int, ...]:
    return _projection_impl(
        k_size,
        n_size,
        tile_n,
        request_bytes,
        effective_seed,
        None,
    )


def _projection_impl(
    k_size: int,
    n_size: int,
    tile_n: int,
    request_bytes: int,
    effective_seed: int,
    poll: Callable[[], None] | None,
) -> tuple[int, ...]:
    if min(k_size, n_size, tile_n, request_bytes) <= 0:
        raise ValueError("projection dimensions must be positive")
    if request_bytes % 32:
        raise ValueError("request_bytes must be a multiple of 32")
    stride = ((k_size * tile_n + 31) // 32) * 32
    activations = tuple(
        _signed_int8(
            (
                (effective_seed ^ 0xA5A5A5A5A5A5A5A5)
                + index * 0x45D9F3B
            )
            & 0xFF
        )
        for index in range(k_size)
    )
    result: list[int] = []
    for output in range(n_size):
        if poll is not None:
            poll()
        tile = output // tile_n
        column = output % tile_n
        column_base = column * k_size
        total = 0
        for index, activation in enumerate(activations):
            logical = column_base + index
            chunk = logical // request_bytes
            offset = logical % request_bytes
            address = tile * stride + chunk * request_bytes
            weight = _signed_int8(
                (
                    effective_seed
                    + address
                    + offset * 0x9E3779B1
                )
                & 0xFF
            )
            total += activation * weight
        if not -(1 << 31) <= total < (1 << 31):
            raise OverflowError("G07 direct result exceeds signed INT32")
        result.append(total)
    return tuple(result)


def projection(
    workload: str,
    *,
    k: int,
    n: int,
    tile_n: int,
    request_bytes: int,
    seed: int,
    poll: Callable[[], None] | None = None,
) -> tuple[int, ...]:
    if not isinstance(workload, str) or not workload:
        raise ValueError("workload must be a nonempty string")
    if (
        not isinstance(seed, int)
        or isinstance(seed, bool)
        or not 0 <= seed < 1 << 53
    ):
        raise ValueError("seed must be an exact JSON integer")
    if poll is None:
        return _projection_cached(
            k, n, tile_n, request_bytes, seed & 0xFF
        )
    return _projection_impl(
        k, n, tile_n, request_bytes, seed & 0xFF, poll
    )


def packed_result(values: tuple[int, ...]) -> bytes:
    for value in values:
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or not -(1 << 31) <= value < (1 << 31)
        ):
            raise OverflowError("G07 result is not signed INT32")
    return struct.pack(f"<{len(values)}i", *values)
