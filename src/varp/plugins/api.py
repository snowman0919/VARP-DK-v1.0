"""Stable Python reference interfaces shared by G03 plugins."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence

from varp.generated_contract import Request


@dataclass(frozen=True)
class QueueEntry:
    request: Request
    accepted_at: int
    priority: int = 0


@dataclass(frozen=True)
class Geometry:
    channels: int
    ranks: int
    banks: int
    rows: int
    columns: int
    burst_bytes: int

    def validate(self) -> None:
        if min(
            self.channels,
            self.ranks,
            self.banks,
            self.rows,
            self.columns,
            self.burst_bytes,
        ) <= 0:
            raise ValueError("geometry dimensions must be positive")


@dataclass(frozen=True)
class AddressLocation:
    channel: int
    rank: int
    bank: int
    row: int
    column: int


@dataclass(frozen=True)
class PrefetchCandidate:
    address_bytes: int
    length_bytes: int
    tile_id: int
    stream_id: int


class QueuePolicy(Protocol):
    def select(self, entries: Sequence[QueueEntry], now: int) -> int: ...


class AddressMapper(Protocol):
    def map(self, request: Request, geometry: Geometry) -> AddressLocation: ...


class PrefetchPolicy(Protocol):
    def observe(
        self,
        request: Request,
        *,
        is_prefetch: bool = False,
        memory_queue_occupancy: int = 0,
        memory_queue_depth: int = 8,
    ) -> bool: ...

    def candidates(self) -> tuple[PrefetchCandidate, ...]: ...

    def accept(self, candidate: PrefetchCandidate) -> None: ...

    def reset(self) -> None: ...


class WorkloadPlugin(Protocol):
    def configure(self, *, seed: int = 0) -> None: ...

    def reset(self) -> None: ...

    def has_next(self) -> bool: ...

    def next_request(self) -> Request: ...

    def generate(self, limit: int | None = None) -> tuple[Request, ...]: ...

    def expected_data_tag(self, request: Request) -> int: ...
