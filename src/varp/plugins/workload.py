"""Deterministic projection workload reference plugins."""

from __future__ import annotations

from dataclasses import dataclass

from varp.generated_contract import Request


def fnv1a64(payload: bytes) -> int:
    value = 0xCBF29CE484222325
    for byte in payload:
        value ^= byte
        value = (value * 0x100000001B3) & ((1 << 64) - 1)
    return value


@dataclass
class ProjectionWorkload:
    k: int
    n: int
    request_bytes: int = 128
    tile_n: int = 4
    element_bytes: int = 1
    tile_k: int = 16
    batch: int = 1
    dtype: str = "int8"

    def __post_init__(self) -> None:
        self.configure(seed=0)

    def configure(
        self,
        *,
        seed: int = 0,
        k: int | None = None,
        n: int | None = None,
        request_bytes: int | None = None,
        tile_n: int | None = None,
        element_bytes: int | None = None,
        tile_k: int | None = None,
        batch: int | None = None,
        dtype: str | None = None,
    ) -> None:
        for name, value in (
            ("k", k),
            ("n", n),
            ("request_bytes", request_bytes),
            ("tile_n", tile_n),
            ("element_bytes", element_bytes),
            ("tile_k", tile_k),
            ("batch", batch),
            ("dtype", dtype),
        ):
            if value is not None:
                setattr(self, name, value)
        if self.k <= 0 or self.n <= 0:
            raise ValueError("projection dimensions must be positive")
        if self.request_bytes < 32 or self.request_bytes % 32:
            raise ValueError("request_bytes must be a positive multiple of 32")
        if (
            self.tile_n <= 0
            or self.element_bytes <= 0
            or self.tile_k <= 0
            or self.batch <= 0
        ):
            raise ValueError("tile and element dimensions must be positive")
        if max(
            self.k,
            self.n,
            self.tile_k,
            self.tile_n,
            self.request_bytes,
        ) > (1 << 31) - 1:
            raise ValueError("configuration exceeds Scala Int capacity")
        if self.dtype != "int8" or self.element_bytes != 1:
            raise ValueError("G03 projection workloads require INT8 elements")
        if seed < 0 or seed >= 1 << 64:
            raise ValueError("seed must be an unsigned 64-bit integer")
        if self.batch > 1 << 16:
            raise ValueError("batch exceeds RequestV1 stream_id capacity")
        if self.batch * self.tile_count > (1 << 31) - 1:
            raise ValueError("tiles exceed G03 cross-language capacity")
        if max(
            self._tile_chunks(0),
            self._tile_chunks(self.tile_count - 1),
        ) > (1 << 16) - 1:
            raise ValueError("tile exceeds RequestV1 burst_count capacity")
        if self.request_count > (1 << 31) - 1:
            raise ValueError("trace exceeds G03 cross-language capacity")
        if self.address_limit > 1 << 64:
            raise ValueError("trace exceeds RequestV1 address capacity")
        self.seed = seed
        self.reset()

    def reset(self) -> None:
        self._batch = 0
        self._tile = 0
        self._chunk = 0
        self._request_id = 0

    @property
    def tile_count(self) -> int:
        return (self.n + self.tile_n - 1) // self.tile_n

    def _tile_bytes(self, tile: int) -> int:
        columns = min(self.tile_n, self.n - tile * self.tile_n)
        return self.k * columns * self.element_bytes

    def _tile_chunks(self, tile: int) -> int:
        return (
            self._tile_bytes(tile) + self.request_bytes - 1
        ) // self.request_bytes

    @property
    def tile_stride_bytes(self) -> int:
        logical = self.k * self.tile_n * self.element_bytes
        return ((logical + 31) // 32) * 32

    @property
    def address_limit(self) -> int:
        return self.batch * self.tile_count * self.tile_stride_bytes

    @property
    def request_count(self) -> int:
        full = self._tile_chunks(0)
        last = self._tile_chunks(self.tile_count - 1)
        return self.batch * (full * (self.tile_count - 1) + last)

    def has_next(self) -> bool:
        return self._batch < self.batch

    def next_request(self) -> Request:
        if not self.has_next():
            raise StopIteration("workload is exhausted")
        tile = self._tile
        chunk = self._chunk
        chunks = self._tile_chunks(tile)
        tile_base = (
            (self._batch * self.tile_count + tile)
            * self.tile_stride_bytes
        )
        address = tile_base + chunk * self.request_bytes
        remaining = self._tile_bytes(tile) - chunk * self.request_bytes
        length = min(
            self.request_bytes,
            ((remaining + 31) // 32) * 32,
        )
        global_tile = self._batch * self.tile_count + tile
        item = Request(
            request_id=self._request_id,
            sequence_id=self._request_id,
            address_bytes=address,
            length_bytes=length,
            tile_id=global_tile,
            stream_id=self._batch,
            burst_index=chunk,
            burst_count=chunks,
            operation=0,
            traffic_class=0,
            flags=1 if chunk + 1 == chunks else 0,
            reserved=0,
        )
        self._request_id += 1
        self._chunk += 1
        if self._chunk == chunks:
            self._tile += 1
            self._chunk = 0
            if self._tile == self.tile_count:
                self._batch += 1
                self._tile = 0
        return item

    def generate(self, limit: int | None = None) -> tuple[Request, ...]:
        total = self.request_count
        count = total
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must be nonnegative")
            count = min(count, limit)
        self.reset()
        result = tuple(self.next_request() for _ in range(count))
        self.reset()
        return result

    def expected_payload(self, request: Request) -> bytes:
        return bytes(
            (
                self.seed
                + request.address_bytes
                + offset * 0x9E3779B1
            )
            & 0xFF
            for offset in range(request.length_bytes)
        )

    def expected_data_tag(self, request: Request) -> int:
        return fnv1a64(self.expected_payload(request))


class AttentionWorkload(ProjectionWorkload):
    def __init__(self, **configuration: object) -> None:
        super().__init__(1024, 1152)
        if configuration:
            self.configure(**configuration)


class LmHeadWorkload(ProjectionWorkload):
    def __init__(self, **configuration: object) -> None:
        super().__init__(1152, 4096)
        if configuration:
            self.configure(**configuration)


class MlpWorkload(ProjectionWorkload):
    def __init__(self, **configuration: object) -> None:
        super().__init__(1152, 6912)
        if configuration:
            self.configure(**configuration)
