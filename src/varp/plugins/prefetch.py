"""Reference prefetch candidate policies."""

from __future__ import annotations

from varp.generated_contract import Request
from varp.plugins.api import PrefetchCandidate


class NoPrefetch:
    def bind_context(
        self, *, tile_stride_bytes: int, address_limit: int
    ) -> None:
        del tile_stride_bytes
        del address_limit

    def observe(
        self,
        request: Request,
        *,
        is_prefetch: bool = False,
        memory_queue_occupancy: int = 0,
        memory_queue_depth: int = 8,
    ) -> bool:
        del request
        del is_prefetch
        del memory_queue_occupancy
        del memory_queue_depth
        return True

    def candidates(self) -> tuple[PrefetchCandidate, ...]:
        return ()

    def accept(self, candidate: PrefetchCandidate) -> None:
        raise ValueError(f"no prefetch candidate to accept: {candidate}")

    def reset(self) -> None:
        return None


class SequentialNextTilePrefetch:
    def __init__(
        self,
        *,
        tile_stride_bytes: int = 128,
        address_limit: int = 1 << 64,
        max_candidates: int = 1,
    ) -> None:
        if tile_stride_bytes <= 0:
            raise ValueError("tile_stride_bytes must be positive")
        if address_limit <= 0:
            raise ValueError("address_limit must be positive")
        if max_candidates != 1:
            raise ValueError("reference policy supports exactly one candidate")
        self.tile_stride_bytes = tile_stride_bytes
        self.address_limit = address_limit
        self.max_candidates = max_candidates
        self.reset()

    def bind_context(
        self, *, tile_stride_bytes: int, address_limit: int
    ) -> None:
        if tile_stride_bytes <= 0 or tile_stride_bytes % 32:
            raise ValueError("tile_stride_bytes must be positive and aligned")
        if address_limit <= 0 or address_limit > 1 << 64:
            raise ValueError("address_limit must fit unsigned 64-bit space")
        self.tile_stride_bytes = tile_stride_bytes
        self.address_limit = address_limit
        self.reset()

    def observe(
        self,
        request: Request,
        *,
        is_prefetch: bool = False,
        memory_queue_occupancy: int = 0,
        memory_queue_depth: int = 8,
    ) -> bool:
        del memory_queue_occupancy
        del memory_queue_depth
        if self._pending is not None:
            return False
        if is_prefetch:
            return True
        next_address = request.address_bytes + self.tile_stride_bytes
        if next_address + request.length_bytes > self.address_limit:
            return True
        candidate = PrefetchCandidate(
            address_bytes=next_address,
            length_bytes=request.length_bytes,
            tile_id=request.tile_id + 1,
            stream_id=request.stream_id,
        )
        key = (candidate.address_bytes, candidate.length_bytes)
        if key != self._last_accepted:
            self._pending = candidate
        return True

    def candidates(self) -> tuple[PrefetchCandidate, ...]:
        return () if self._pending is None else (self._pending,)

    def accept(self, candidate: PrefetchCandidate) -> None:
        if candidate != self._pending:
            raise ValueError("candidate was not pending")
        self._last_accepted = (
            candidate.address_bytes,
            candidate.length_bytes,
        )
        self._pending = None

    def reset(self) -> None:
        self._pending: PrefetchCandidate | None = None
        self._last_accepted: tuple[int, int] | None = None


class FixedDistancePrefetch(SequentialNextTilePrefetch):
    def __init__(
        self,
        *,
        distance_tiles: int = 2,
        tile_stride_bytes: int = 128,
        address_limit: int = 1 << 64,
    ) -> None:
        if distance_tiles not in (2, 4, 8):
            raise ValueError("fixed prefetch distance must be 2, 4, or 8")
        self.distance_tiles = distance_tiles
        super().__init__(
            tile_stride_bytes=tile_stride_bytes,
            address_limit=address_limit,
        )

    def observe(
        self,
        request: Request,
        *,
        is_prefetch: bool = False,
        memory_queue_occupancy: int = 0,
        memory_queue_depth: int = 8,
    ) -> bool:
        del memory_queue_occupancy
        del memory_queue_depth
        if self._pending is not None:
            return False
        if is_prefetch:
            return True
        next_address = (
            request.address_bytes
            + self.distance_tiles * self.tile_stride_bytes
        )
        if next_address + request.length_bytes > self.address_limit:
            return True
        candidate = PrefetchCandidate(
            address_bytes=next_address,
            length_bytes=request.length_bytes,
            tile_id=request.tile_id + self.distance_tiles,
            stream_id=request.stream_id,
        )
        key = (candidate.address_bytes, candidate.length_bytes)
        if key != self._last_accepted:
            self._pending = candidate
        return True


class AdaptiveThresholdPrefetch(SequentialNextTilePrefetch):
    def observe(
        self,
        request: Request,
        *,
        is_prefetch: bool = False,
        memory_queue_occupancy: int = 0,
        memory_queue_depth: int = 8,
    ) -> bool:
        if memory_queue_depth <= 0:
            raise ValueError("memory_queue_depth must be positive")
        if not 0 <= memory_queue_occupancy <= memory_queue_depth:
            raise ValueError("memory queue occupancy is out of range")
        if self._pending is not None:
            return False
        if is_prefetch or 2 * memory_queue_occupancy > memory_queue_depth:
            return True
        return super().observe(request)
