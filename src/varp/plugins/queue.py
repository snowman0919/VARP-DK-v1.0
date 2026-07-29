"""Reference queue selection policies."""

from __future__ import annotations

from collections.abc import Sequence

from varp.plugins.api import QueueEntry


class StatefulQueue:
    """Full bounded queue API shared by selection-policy plugins."""

    def __init__(self, *, capacity: int = 16) -> None:
        if capacity <= 0:
            raise ValueError("queue capacity must be positive")
        self.capacity = capacity
        self._entries: list[QueueEntry] = []

    @property
    def occupancy(self) -> int:
        return len(self._entries)

    def can_accept(self, *, will_pop: bool = False) -> bool:
        return self.occupancy < self.capacity or (
            will_pop and self.occupancy > 0
        )

    def push(self, entry: QueueEntry) -> None:
        if not self.can_accept():
            raise OverflowError("queue is full")
        self._entries.append(entry)

    def selected(self, now: int) -> QueueEntry:
        return self._entries[self.select(self._entries, now)]

    def pop(self, now: int) -> QueueEntry:
        return self._entries.pop(self.select(self._entries, now))

    def age_metadata(self, now: int) -> tuple[int, ...]:
        if any(entry.accepted_at > now for entry in self._entries):
            raise ValueError("queue entry originates in the future")
        return tuple(now - entry.accepted_at for entry in self._entries)

    def step(
        self,
        *,
        now: int,
        push_entry: QueueEntry | None = None,
        pop: bool = False,
    ) -> QueueEntry | None:
        if push_entry is not None and not self.can_accept(will_pop=pop):
            raise OverflowError("queue is full")
        popped = self.pop(now) if pop else None
        if push_entry is not None:
            self.push(push_entry)
        return popped

    def reset(self) -> None:
        self._entries.clear()


class FifoQueue(StatefulQueue):
    def select(self, entries: Sequence[QueueEntry], now: int) -> int:
        del now
        if not entries:
            raise ValueError("cannot select from an empty queue")
        return 0


class AgeAwareFifoQueue(StatefulQueue):
    def select(self, entries: Sequence[QueueEntry], now: int) -> int:
        if not entries:
            raise ValueError("cannot select from an empty queue")
        if any(entry.accepted_at > now for entry in entries):
            raise ValueError("queue entry originates in the future")
        return min(
            range(len(entries)),
            key=lambda index: (
                entries[index].accepted_at,
                entries[index].request.request_id,
            ),
        )


class PriorityQueue(StatefulQueue):
    """Documented example plugin: larger priority wins, then age, then ID."""

    def select(self, entries: Sequence[QueueEntry], now: int) -> int:
        if not entries:
            raise ValueError("cannot select from an empty queue")
        if any(entry.accepted_at > now for entry in entries):
            raise ValueError("queue entry originates in the future")
        return min(
            range(len(entries)),
            key=lambda index: (
                -entries[index].priority,
                entries[index].accepted_at,
                entries[index].request.request_id,
            ),
        )


class ReferenceQueue(StatefulQueue):
    """Bounded queue state with explicit same-edge pop/push semantics."""

    def __init__(self, policy: object, capacity: int) -> None:
        super().__init__(capacity=capacity)
        self.policy = policy

    def select(self, entries: Sequence[QueueEntry], now: int) -> int:
        return self.policy.select(entries, now)
